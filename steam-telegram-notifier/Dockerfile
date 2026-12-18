# Dockerfile مخصوص Hugging Face Spaces (رایگان) و هر سرور Docker دیگری
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py ./
COPY config.example.json ./

# برون‌دهی لاگ بدون بافر تا در لاگ سرویس زنده دیده شود
ENV PYTHONUNBUFFERED=1

# Hugging Face Spaces روی پورت 7860 منتظر می‌ماند
EXPOSE 7860

CMD ["python", "bot.py", "--http-port", "7860"]
