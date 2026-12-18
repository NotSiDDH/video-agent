FROM python:3.10-slim

WORKDIR /app

# Install system dependencies including ffmpeg and build tools
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    git \
    curl \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# Install Node.js for hyperframes & frontend components
RUN curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y nodejs \
    && rm -rf /var/lib/apt/lists/*

# Copy package configuration files and local wheels
COPY pyproject.toml package.json ./
COPY .wheels /app/.wheels

# Install Node dependencies
RUN npm install

# Copy source code
COPY . .

# Install dependencies from local wheels and package locally
RUN pip install --no-index --find-links=/app/.wheels click python-dotenv && \
    pip install --no-cache-dir --no-build-isolation -e .

# Expose any required ports (e.g., for web/API if applicable)
EXPOSE 8000

# Default entrypoint command using python -m auteur.cli
ENTRYPOINT ["python", "-m", "auteur.cli"]
CMD ["--help"]
