FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Only the code and the example plan. Settings and data come from outside, at run time.
COPY app ./app
COPY data/plan.json ./data/plan.json
ENV DB_PATH=/data/tracker.db
# run as an unprivileged user, not root
RUN useradd --create-home app && mkdir -p /data && chown app /data
USER app
VOLUME /data
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
