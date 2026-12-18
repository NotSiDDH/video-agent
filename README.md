# Auteur

Auteur is an advanced video processing agent and pipeline framework designed to automate video composition, effects rendering, and media workflows using Python, FFmpeg, Hyperframes, and GSAP.

---

## Table of Contents
1. [System Requirements](#system-requirements)
2. [Setup Instructions](#setup-instructions)
   - [Linux / macOS Setup](#linux--macos-setup)
   - [Windows Setup](#windows-setup)
   - [Docker Setup](#docker-setup)
3. [Build, Start, Stop & Update](#build-start-stop--update)
4. [Worker Job Format](#worker-job-format)
5. [CLI Commands](#cli-commands)

---

## System Requirements

- Python >= 3.10
- Node.js >= 18.x & npm
- FFmpeg (installed and available in system PATH)
- Docker & Docker Compose (optional, for containerized deployment)

---

## Setup Instructions

### Linux / macOS Setup

1. Clone the repository and navigate into the directory:
   ```bash
   git clone <repository-url>
   cd video-agent
   ```

2. Create and activate a Python virtual environment:
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   ```

3. Install Python and Node dependencies:
   ```bash
   pip install --upgrade pip
   pip install -e .
   npm install
   ```

4. Configure environment variables:
   ```bash
   cp .env.example .env
   # Edit .env with your API keys and configuration
   ```

### Windows Setup

1. Open PowerShell or Command Prompt and clone the repository:
   ```cmd
   git clone <repository-url>
   cd video-agent
   ```

2. Create and activate a Python virtual environment:
   ```cmd
   python -m venv venv
   .\venv\Scripts\Activate
   ```

3. Install Python and Node dependencies:
   ```cmd
   pip install --upgrade pip
   pip install -e .
   npm install
   ```

4. Configure environment variables:
   ```cmd
   copy .env.example .env
   # Edit .env with your API keys and configuration
   ```

### Docker Setup

1. Ensure Docker and Docker Compose are installed and running.
2. Create your `.env` file from `.env.example`:
   ```bash
   cp .env.example .env
   ```
3. Build the Docker container:
   ```bash
   docker-compose build
   ```

---

## Build, Start, Stop & Update

### Using Docker Compose

- **Build / Rebuild:**
  ```bash
  docker-compose build --no-cache
  ```
- **Start Services:**
  ```bash
  docker-compose up -d
  ```
- **View Logs:**
  ```bash
  docker-compose logs -f
  ```
- **Stop Services:**
  ```bash
  docker-compose down
  ```
- **Update (Pull & Restart):**
  ```bash
  git pull
  docker-compose down
  docker-compose build --no-cache
  docker-compose up -d
  ```

---

## Worker Job Format

Jobs are defined using JSON structures containing input assets, timeline composition instructions, and target render properties. Example `job.json`:

```json
{
  "job_id": "job_12345",
  "output": {
    "resolution": "1920x1080",
    "fps": 30,
    "format": "mp4"
  },
  "timeline": [
    {
      "track": 1,
      "type": "video",
      "source": "assets/intro.mp4",
      "start": 0,
      "duration": 5
    },
    {
      "track": 2,
      "type": "text",
      "content": "Welcome to Auteur",
      "animation": "gsap",
      "start": 1,
      "duration": 3
    }
  ]
}
```

---

## CLI Commands

The package exposes the `auteur` console script command:

- **Show Help:**
  ```bash
  auteur --help
  ```
- **Start Worker:**
  ```bash
  auteur worker --config job.json --verbose
  ```
- **Check Job Status:**
  ```bash
  auteur status job_12345
  ```
