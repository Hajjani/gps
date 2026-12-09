<h1 align="center">🧭 GPS: General Problem Solver</h1>

GPS is a local web application that uses two cooperating LLM agents to solve problems autonomously. **Model 1** is the planner: it breaks the problem into steps, tracks progress, and guides the work. **Model 2** is the solver: it writes and runs files inside a sandboxed workspace, using commands and web search to complete each step.

Everything runs through a browser GUI (Flask) with live logs, file inspection, pause/resume/stop, model hot-swapping, failover between multiple models, and manual approval for privileged commands.

## Features

- Two-agent plan/solve loop with `steps.md`, `knowledge.md`, `help.md`, and `log.md` coordination
- Support for OpenAI, Anthropic, Google, Groq, Ollama, LM Studio, and custom OpenAI-compatible providers
- Multi-model failover with retries and exponential backoff
- Sandboxed workspace: model edits are restricted to `ExperDir`
- Privilege gate: ask, allow-all, or block-all for privileged commands
- Web search and command execution tools
- Final results written to `nutchell.md`

## Architecture
![architecture](asset/gps_architecture.png)

## Requirements

- Python 3.10+
- Flask (see `requirements.txt`)

## Run

```bash
pip install -r requirements.txt
python run.py
```

Then open http://127.0.0.1:5000, enter a problem, choose a working directory, and configure the two model slots.

## Project Layout

- `run.py` — entry point
- `backend/main.py` — server launcher
- `backend/server.py` — Flask web server and application state
- `backend/agent.py` — planner/solver agent loop
- `backend/llm.py` — provider clients and model handling
- `backend/tools.py` — command execution, file, and search tools
- `backend/workspace.py` — workspace files and sandboxed `ExperDir`
- `backend/config.py` — configuration and defaults
- `frontend/templates/`, `frontend/static/` — web UI
