# DPR Checker web app.  Build:  docker build -t dpr-checker .   Run:  docker run -p 8000:8000 dpr-checker
# The image includes data/ and out/ from the build folder: run the pipeline locally first (or press "Run" in the app).
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8000
CMD ["uvicorn", "src.web:app", "--host", "0.0.0.0", "--port", "8000"]
