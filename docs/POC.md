
# CodeSense: Proof of Concept (POC) Implementation Guide

## 1. Project Overview
CodeSense is a local CLI-based autonomous software engineering agent. It utilizes a multi-agent system to discover bugs, synthesize code fixes, and rigorously validate those fixes in an isolated local Docker container before presenting the final patch.

**Target Architecture:**
This POC runs locally against the user's current working directory. It uses a cyclic LangGraph state machine to route tasks between three specialized agents: Hunter, Coder, and Evaluator.



## 2. Technology Stack
* **Language:** Python 3.12+
* **Orchestration:** LangGraph (State Machine / Cyclic Graphs)
* **LLM Integration:** LiteLLM (Abstraction layer for OpenRouter/Together AI open-weights models like DeepSeek/Llama)
* **CLI Framework:** Typer (Command routing) + Rich (Terminal UI, Spinners, Live Tables)
* **File Operations:** Standard Python `os` and `pathlib` (wrapped as LangChain `@tool`s)
* **Docker Execution:** `docker` (Python SDK / `docker-py`)
* **Data Validation:** Pydantic

## 3. Directory Structure
```text
codesense/
├── codesense/
│   ├── __init__.py
│   ├── cli.py               # Typer & Rich setup
│   ├── graph.py             # LangGraph state machine definition
│   ├── state.py             # Pydantic models & TypedDict for Graph State
│   ├── agents/
│   │   ├── __init__.py
│   │   ├── hunter.py        # Discovery logic
│   │   ├── coder.py         # Synthesis logic
│   │   └── evaluator.py     # Docker validation logic
│   └── tools/
│       ├── __init__.py
│       ├── file_tools.py    # os/pathlib tools for reading/writing local files
│       └── docker_tools.py  # docker-py wrapper for running test containers
├── requirements.txt
└── .env                     # API keys (OPENROUTER_API_KEY, etc.)