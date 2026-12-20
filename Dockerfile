FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py monitor.py auth.py mailer.py ./
COPY static ./static
ENV DB_PATH=/data/pulsewatch_v2.db
RUN mkdir /data
EXPOSE 8000
CMD ["sh","-c","uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
