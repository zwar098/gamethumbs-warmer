FROM python:3.12-alpine

RUN apk add --no-cache tzdata

WORKDIR /app
COPY warmer.py .

ENV PYTHONUNBUFFERED=1

CMD ["python", "warmer.py"]
