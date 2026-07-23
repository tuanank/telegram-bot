FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY ban.py .
COPY tele_shop_config.json .

CMD ["python", "ban.py"]
