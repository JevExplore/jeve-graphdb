"""Text2Cypher가 만든 Cypher를 실행 전에 검사하고, 시간 제한과 결과 수 상한을 걸어 실행한다 (#23).

LLM이 쓴 쿼리라 그대로 믿지 않는다.
- 쓰기 거부: 데이터를 바꾸는 문장, 프로시저 호출, 관리 명령이 있으면 실행하지 않는다.
  실행은 읽기 전용 세션이라 쓰기는 어차피 실패하지만, 그 앞에서 한 번 더 막아 서버에 보내지 않는다.
- 코드는 파라미터로만: 코드값(V0001, S0036 같은)을 문장에 직접 쓰면 막는다. 질의 정규화가 확정한 코드를 그대로 쓰게 하기 위해서다.
- 쓴 파라미터는 모두 넘겨받은 것이어야 한다.
- 시간 제한은 3초. 정상 쿼리는 0.03초 안에 끝나고, 그보다 훨씬 오래 걸리면 LLM이 쿼리를 잘못 짠 경우라 일찍 멈춘다.
- 결과는 MAX_ROWS행까지만 돌려주고 잘렸는지 표시한다.

검사에 걸리면 CypherRejected(ValueError)를 낸다.
"""
import re

from neo4j import READ_ACCESS

from cypher_conversion.run import driver

TIMEOUT_SECONDS = 3
MAX_ROWS = 500

# 데이터를 바꾸는 절. 어디에 있어도 막는다. 속성(n.set), 파라미터($delete)는 걸리지 않게 앞에 점, $, 글자가 없을 때만 본다.
# INSERT는 Neo4j 5.18부터 CREATE와 같다 (공용 5.26, 로컬 2026.10 둘 다 해당)
WRITE_CLAUSES = ["CREATE", "INSERT", "MERGE", "DELETE", "DETACH", "SET", "REMOVE", "DROP", "FOREACH", r"LOAD\s+CSV"]
KEYWORD = re.compile(rf"(?<![\w.$`])({'|'.join(WRITE_CLAUSES)})\b", re.IGNORECASE)
# 사용자, 권한, DB를 다루는 명령(SHOW USERS, STOP DATABASE 등). 쿼리 맨 앞에 올 때만 막는다.
# 같은 단어를 별칭이나 맵 키로 쓰는 쿼리(count(*) AS start, {start: 1})는 통과시키기 위해서다
SERVER_COMMANDS = ["SHOW", "GRANT", "DENY", "REVOKE", "ALTER", "RENAME", "START", "STOP", "TERMINATE", "USE"]
SERVER_COMMAND = re.compile(rf"^\s*({'|'.join(SERVER_COMMANDS)})\b", re.IGNORECASE)
# CALL 뒤에 프로시저 이름(db.labels, apoc.x)이 오면 막는다. 서브쿼리 CALL { }, CALL (p) { }는 허용한다
PROCEDURE = re.compile(r"(?<![\w.$`])CALL\b(?!\s*[{(])", re.IGNORECASE)
# RETURN apoc.cypher.runFirstColumnSingle(...) 같은 내장/확장 네임스페이스 함수 호출을 막는다.
# 변수명이 db/gds인 속성 조회(db.id, gds.name)를 오탐하지 않도록 뒤에 호출 괄호 '('가 오는 형태만 차단한다.
NAMESPACE_CALL = re.compile(
    r"(?<![\w.$`])(?:apoc|db|dbms|gds)(?:\s*\.\s*\w+)+\s*\(",
    re.IGNORECASE,
)
IN_TRANSACTIONS = re.compile(r"\bIN\s+(\d+\s+)?(CONCURRENT\s+)?TRANSACTIONS\b", re.IGNORECASE)
PARAM = re.compile(r"\$(\w+)")
CODE = re.compile(r"[A-Z]\d{4}", re.IGNORECASE)  # 앞뒤 공백은 떼고 본다 (' v0152'도 코드)

# 문자열, 백틱 이름, 주석. 이 안의 단어는 키워드 검사에서 뺀다 (예: 'SET'이라는 값, `delete` 이름).
# 한 줄 주석은 Neo4j처럼 CR, LF 어느 쪽에서도 끝난다 (CR 뒤 절을 주석으로 보고 검사에서 빼지 않게).
# 한 정규식으로 왼쪽부터 읽어 먼저 시작한 쪽을 따른다. 따로 지우면 'http://x' 안의 //를 주석으로 보고 뒤를 날린다
TOKEN = re.compile(r"""'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|`(?:[^`]|``)*`|//[^\r\n]*|/\*.*?\*/""", re.DOTALL)


class CypherRejected(ValueError):
    pass


def split_tokens(cypher):
    """(문자열, 백틱 이름, 주석을 비운 문장, 문자열 값 목록)."""
    values = []

    def blank(m):
        token = m[0]
        if token[0] in "'\"":
            values.append(token[1:-1])
            return "''"
        return "``" if token[0] == "`" else " "

    return TOKEN.sub(blank, cypher), values


def _unquoted_namespaces(cypher):
    """문자열·주석은 비우고 백틱 식별자만 벗겨 `apoc`.x 같은 네임스페이스 호출 우회를 검사한다."""
    def replace(m):
        token = m[0]
        if token[0] in "'\"":
            return "''"
        if token[0] == "`":
            return token[1:-1].replace("``", "`")
        return " "

    return TOKEN.sub(replace, cypher)


def check_cypher(cypher, params):
    """실행해도 되는 쿼리인지 검사한다. 안 되면 CypherRejected."""
    if not isinstance(cypher, str) or not cypher.strip():
        raise CypherRejected("빈 쿼리")
    if not isinstance(params, dict):
        raise CypherRejected("파라미터는 dict여야 한다")
    text, values = split_tokens(cypher)
    if ";" in text.strip().rstrip(";"):
        raise CypherRejected("쿼리는 하나만 실행한다")
    if m := KEYWORD.search(text):
        raise CypherRejected(f"읽기 전용이 아닌 절: {m[1].upper()}")
    if m := SERVER_COMMAND.search(text):
        raise CypherRejected(f"서버 관리용 명령: {m[1].upper()}")
    if PROCEDURE.search(text):
        raise CypherRejected("프로시저 호출은 허용하지 않는다")
    if NAMESPACE_CALL.search(text) or NAMESPACE_CALL.search(_unquoted_namespaces(cypher)):
        raise CypherRejected("확장 함수 호출은 허용하지 않는다")
    if IN_TRANSACTIONS.search(text):
        raise CypherRejected("CALL { } IN TRANSACTIONS는 허용하지 않는다")
    if codes := [s for s in values if CODE.fullmatch(s.strip())]:
        raise CypherRejected(f"코드는 파라미터로 넘긴다: {', '.join(codes)}")
    if missing := sorted(set(PARAM.findall(text)) - set(params)):
        raise CypherRejected(f"넘겨받지 않은 파라미터: {', '.join('$' + p for p in missing)}")


def run_checked(cypher, params, max_rows=MAX_ROWS, timeout=TIMEOUT_SECONDS, include_columns=False):
    """검사한 뒤 읽기 전용, 시간 제한(초)으로 한 번만 실행한다. (행 목록, 잘렸는지) 또는 include_columns=True면 열 목록까지.

    execute_read는 일시 오류가 나면 드라이버가 알아서 다시 시도해 시간 제한을 넘길 수 있어 쓰지 않는다.
    """
    check_cypher(cypher, params)
    with driver().session(default_access_mode=READ_ACCESS) as session:
        with session.begin_transaction(timeout=timeout) as tx:
            result = tx.run(cypher, params)
            columns = list(result.keys())
            rows = [r.data() for r in result.fetch(max_rows + 1)]
            result.consume()  # 남은 행은 받지 않고 버린다
    if include_columns:
        return rows[:max_rows], len(rows) > max_rows, columns
    return rows[:max_rows], len(rows) > max_rows
