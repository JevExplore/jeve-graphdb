"""RDS ops.outbox → Neo4j (#163). jev가 쓴 참여·사람 기술 이벤트로 바뀐 사람만 그래프에 다시 맞춘다.

load.main --live --outbox 흐름
1. claim: pending(또는 lease가 끝난 sending) 이벤트를 sending으로 바꾸고 커밋한다. lease가 끝났는데 이미 MAX_ATTEMPTS번
   잡은 이벤트(작업이 제한 시간으로 끊겨 finish를 못 부른 경우)는 다시 잡지 않고 failed로 돌린다
2. 그 뒤에 RDS 스냅샷을 읽는다 (read_live). 잡은 이벤트는 이미 커밋된 것이라 그 변경이 스냅샷에 다 들어 있다
3. load.plan이 전체 재적재 / 바뀐 사람만 / 건너뜀을 고른다
4. Neo4j 커밋 뒤 finish(ok=True)로 sent. 실패하면 pending으로 되돌리고 MAX_ATTEMPTS번 넘으면 failed
5. failed 이벤트는 다시 잡히지 않아서, 장애로 상한에 닿은 사람은 그 뒤에도 그래프에 안 맞는다. 스냅샷을 읽기 전에 failed
   이벤트 ID를 봐 두고 있으면 전체 재적재로 바꾼 뒤, 커밋이 끝나면 그 ID 중 아직 failed인 것만 sent로 돌린다

이벤트 내용(payload)은 쓰지 않는다. 어떤 사람이 바뀌었는지만 보고, 그 사람의 지금 값은 스냅샷에서 rules로 다시 만든다.
그래서 이벤트 순서가 섞이거나 같은 이벤트를 두 번 봐도 결과가 같다.

RDS 읽기 계정(graph-load-rds)에 ops.outbox 권한이 없으면 claim이 None을 돌려주고, load는 지금처럼 표 해시로만 판단한다.
권한 SQL은 docs/graph_load_standard.md.
"""
import os
import socket
import uuid

MAX_ATTEMPTS = 5
LEASE = "15 minutes"
CLAIM_LIMIT = 20000  # 한 번에 잡는 이벤트 수. 넘으면 남은 건 다음 주기에

CLAIM = """
WITH expired AS (
    UPDATE ops.outbox
       SET status = 'failed', locked_by = NULL, lease_token = NULL, lease_expires_at = NULL,
           last_error = 'LeaseExpired'
     WHERE status = 'sending' AND lease_expires_at < now() AND attempt_count >= %(max)s
), picked AS (
    SELECT event_id FROM ops.outbox
     WHERE attempt_count < %(max)s
       AND (status = 'pending' OR (status = 'sending' AND lease_expires_at < now()))
     ORDER BY created_at
     LIMIT %(limit)s
     FOR UPDATE SKIP LOCKED
)
UPDATE ops.outbox AS o
   SET status = 'sending', locked_by = %(worker)s, lease_token = %(token)s,
       lease_expires_at = now() + %(lease)s::interval, attempt_count = o.attempt_count + 1
  FROM picked
 WHERE o.event_id = picked.event_id
RETURNING o.person_id
"""

SENT = """
UPDATE ops.outbox
   SET status = 'sent', sent_at = now(), locked_by = NULL, lease_token = NULL, lease_expires_at = NULL, last_error = NULL
 WHERE lease_token = %(token)s AND status = 'sending'
"""

FAILED = """
SELECT event_id FROM ops.outbox WHERE status = 'failed' ORDER BY event_id LIMIT %(limit)s
"""

RECONCILED = """
UPDATE ops.outbox
   SET status = 'sent', sent_at = now(), locked_by = NULL, lease_token = NULL, lease_expires_at = NULL, last_error = NULL
 WHERE event_id = ANY(%(ids)s) AND status = 'failed'
"""

RELEASE = """
UPDATE ops.outbox
   SET status = CASE WHEN attempt_count >= %(max)s THEN 'failed' ELSE 'pending' END,
       locked_by = NULL, lease_token = NULL, lease_expires_at = NULL, last_error = %(error)s
 WHERE lease_token = %(token)s AND status = 'sending'
"""


class Claim:
    """잡은 이벤트 묶음. people은 이벤트가 가리키는 사람 ID 집합, count는 이벤트 수."""

    def __init__(self, conn, token, people, count):
        self.conn, self.token, self.people, self.count = conn, token, people, count

    def failed_event_ids(self):
        """재시도 상한에 닿아 failed가 된 이벤트 ID. 스냅샷을 읽기 전에 불러야 그 변경이 스냅샷에 들어 있다."""
        with self.conn.transaction():
            return [row[0] for row in self.conn.execute(FAILED, {"limit": CLAIM_LIMIT}).fetchall()]

    def finish(self, ok, error=None, reconciled_failed_ids=()):
        """ok면 잡은 이벤트를 sent로. reconciled_failed_ids는 전체 재적재로 반영된 failed 이벤트라 같이 sent로 돌린다."""
        with self.conn.transaction():
            if ok:
                self.conn.execute(SENT, {"token": self.token})
                if reconciled_failed_ids:
                    self.conn.execute(RECONCILED, {"ids": list(reconciled_failed_ids)})
            else:
                self.conn.execute(RELEASE, {"token": self.token, "max": MAX_ATTEMPTS, "error": (error or "")[:200]})

    def close(self):
        self.conn.close()


def worker_name():
    return (os.environ.get("HOSTNAME") or socket.gethostname())[:100]


def claim_from(conn, limit=CLAIM_LIMIT):
    """열린 연결(autocommit)로 이벤트를 잡는다. 잡은 게 없어도 Claim을 돌려준다."""
    token = uuid.uuid4()
    with conn.transaction():
        rows = conn.execute(CLAIM, {"limit": limit, "worker": worker_name(), "token": token, "lease": LEASE,
                                    "max": MAX_ATTEMPTS}).fetchall()
    return Claim(conn, token, {row[0] for row in rows}, len(rows))


def claim(conninfo="", limit=CLAIM_LIMIT):
    """RDS에 따로 연결해 이벤트를 잡는다. 권한이 없거나 표가 없으면 경고를 찍고 None."""
    import psycopg
    from psycopg import errors

    conn = psycopg.connect(conninfo, autocommit=True)
    try:
        return claim_from(conn, limit)
    except (errors.InsufficientPrivilege, errors.UndefinedTable) as e:
        conn.close()
        print(f"! ops.outbox를 못 읽음 ({type(e).__name__}). 표 해시로만 판단함 (권한은 docs/graph_load_standard.md)")
        return None
    except Exception:
        conn.close()
        raise
