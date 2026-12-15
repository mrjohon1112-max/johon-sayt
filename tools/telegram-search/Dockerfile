FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY runner.py search_extract.py ./
USER 65534:65534
CMD ["python", "runner.py"]