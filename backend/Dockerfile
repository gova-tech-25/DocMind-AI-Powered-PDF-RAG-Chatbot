FROM python:3.13-slim-bookworm

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HF_HOME=/app/model-cache

# Install system dependencies
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        gcc \
        g++ \
        libgomp1 \
        && rm -rf /var/lib/apt/lists/*

# Copy requirements and install Python dependencies
COPY requirements.txt constraints.txt ./
# The app embeds on CPU. Install the CPU wheel before resolving the app stack.
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu 'torch==2.13.0'
RUN pip install --no-cache-dir -r requirements.txt

# Create application directory
RUN mkdir -p /app/uploads /app/vectorstore /app/logs /app/model-cache /app/temporary-sessions && \
    chmod 700 /app/temporary-sessions

# Copy application source code
COPY app /app/app

# Set ownership to root for simplicity
RUN chown -R root:root /app

# Create non-root user
RUN useradd -m -u 1000 appuser && \
    chown -R appuser:appuser /app/uploads /app/vectorstore /app/logs /app/model-cache /app/temporary-sessions

# Switch to non-root user
USER appuser

# Expose port
EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5)"]

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--log-level", "info"]
