# Imagen para Hugging Face Spaces (SDK Docker). También sirve para correrlo en cualquier lado:
#   docker build -t voz . && docker run -p 7860:7860 voz
FROM python:3.11-slim

RUN useradd -m -u 1000 user
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir -r requirements.txt

COPY --chown=user . .
USER user
ENV HF_HOME=/home/user/.cache/huggingface PYTHONUNBUFFERED=1

EXPOSE 7860
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "7860"]
