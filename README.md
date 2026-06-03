# Langfuse Export Utility

A standalone, lightweight Python utility designed to export traces, generations, and evaluation scores from Langfuse instances without requiring the full Langfuse SDK.

---

## Features

- **Multi-Format Export**: Supports concurrent output to `CSV`, `JSON`, and `JSONL`.
- **Flexible Configuration**: Configurable via Command Line Arguments, a JSON Configuration File (`config.json`), or Environment Variables (`.env`).
- **Dynamic Score Pivoting**: Automatically flattens and pivots evaluation scores into dynamic columns (`score_<name>_value` and `score_<name>_comment`) for clean spreadsheet consumption.
- **Intelligent Text Extraction**: Uses recursive structures to automatically parse stringified JSON payloads and nested responses (e.g. `type: output_text` blocks) to extract clean questions and answers.
- **Target-Oriented API Optimization**: Estimates generation volume before fetching and automatically switches to targeted trace-based retrieval for large datasets to avoid high API load.
- **Resilient Fallback**: Automatically falls back between v2 and v1 Langfuse observations endpoints if the self-hosted instance is older or has different endpoint versions enabled.

---

## Installation

### Prerequisites
- Python 3.8 or higher.

### Steps
1. Install the required dependencies:
   ```bash
   pip install -r requirements.txt
   ```

2. Configure credentials. You can use environment variables or a configuration file.

---

## Configuration

Settings are resolved in the following priority order:  
`CLI Arguments` > `Config File` > `Environment Variables` > `Defaults`

### Option A: Using `config.json` (Recommended)
1. Copy the example configuration:
   ```bash
   cp config.json.example config.json
   ```
2. Edit `config.json` with your settings:
   ```json
   {
     "host": "https://langfuse.eea.europa.eu",
     "public_key": "pk-lf-...",
     "secret_key": "sk-lf-...",
     "period": null,
     "from_date": "2025-01-01",
     "to_date": null,
     "user_ids": "climate-adapt-eea-europa-eu-gpt - Ask Climate Adapt 🕵️‍♀️",
     "formats": "csv,json",
     "output": "langfuse_export"
   }
   ```

### Option B: Using `.env` (Environment Variables)
1. Copy the `.env.example` file:
   ```bash
   cp .env.example .env
   ```
2. Open `.env` and fill in your keys:
   ```env
   LANGFUSE_PUBLIC_KEY=pk-lf-...
   LANGFUSE_SECRET_KEY=sk-lf-...
   LANGFUSE_HOST=https://langfuse.eea.europa.eu
   ```

---

## Running the Utility

Execute the script with your JSON configuration:
```bash
python3 export_langfuse.py -c config.json
```

Or run it directly if it has executable permissions:
```bash
./export_langfuse.py -c config.json
```

### CLI Overrides
You can override specific parameters on the fly via command line arguments:
```bash
# Force relative 24 hours timeframe override
./export_langfuse.py -c config.json --period 24h

# Fetch a different user
./export_langfuse.py -c config.json --user-ids "user_abc"
```

### Help Option
To see all command line flags and descriptions:
```bash
./export_langfuse.py --help
```

---

## Langfuse REST API Integration Details

Instead of installing the full Langfuse Python SDK (which carries heavier dependencies and is primarily designed for application instrumentation), this utility interacts directly with the **Langfuse Public REST API** using standard HTTP requests.

### Endpoints Used
1. **Traces**: `GET /api/public/traces`
   - Used to retrieve core trace metadata (IDs, timestamps, sessions, user IDs) and top-level inputs and outputs.
2. **Observations**: `GET /api/public/v2/observations` (with `type=generation`)
   - Used to retrieve raw LLM generations (prompts/completions) that contain nested output values.
   - If the v2 API is unavailable (common in older self-hosted instances), the script automatically falls back to the v1 observations endpoint `GET /api/public/observations` (using uppercase `type=GENERATION`).
3. **Scores**: `GET /api/public/v2/scores`
   - Used to fetch evaluation metrics, human thumbs-up/down feedback, and review comments, which are subsequently joined with their respective traces in-memory.

### Authentication
All requests are authenticated using standard **HTTP Basic Authentication**:
- **Username**: `LANGFUSE_PUBLIC_KEY`
- **Password**: `LANGFUSE_SECRET_KEY`

### Pagination Mechanisms
Langfuse APIs return paginated results to ensure stability:
- **Offset/Page Pagination**: Traces and older observation endpoints are requested sequentially using `page` and `limit` query parameters.
- **Cursor Pagination**: Newer endpoints (like scores and v2 observations) use cursor-based pagination. The utility parses the `meta.cursor` property from each response payload and passes it as the next `cursor` query parameter to retrieve the subsequent page.
