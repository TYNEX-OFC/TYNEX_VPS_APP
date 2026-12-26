FROM python:3.12-slim
WORKDIR /app
COPY server.py config.env* ./
COPY bot ./bot
COPY static ./static
EXPOSE 8000
CMD ["python", "server.py"]
