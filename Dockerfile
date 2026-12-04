FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY agent agent
COPY cypher_conversion cypher_conversion
COPY graph_load graph_load
COPY query_normalization query_normalization
COPY text2cypher text2cypher
COPY prompts prompts
COPY schemas schemas

RUN useradd --uid 10001 app
USER 10001

EXPOSE 8000
CMD ["uvicorn", "agent.server:app", "--host", "0.0.0.0", "--port", "8000"]
