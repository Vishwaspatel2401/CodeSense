# CodeSense: Technical Specification Document (v1.0 - Demo Architecture)

## 1. Executive Summary

**CodeSense** is an autonomous software engineering pipeline designed to act as an asynchronous background worker for GitHub repositories. Using a multi-agent system, it detects codebase vulnerabilities or bugs, synthesizes fixes with deep contextual awareness, and rigorously tests the code in an isolated Docker environment before opening a human-reviewable Pull Request.

This specification outlines a high-performance, 1-2 day demonstration deployment prioritizing speed, accuracy, and true agentic autonomy over long-term cost efficiency.

## 2. Infrastructure & Deployment (Demo Setup)

To ensure zero cold-start latency and seamless Docker-in-Docker execution for the demo, CodeSense will operate on a single, high-compute virtual machine.

- **Host Machine:** AWS EC2 (`m6i.xlarge` or `c7a.xlarge` recommended).
    
- **Environment:** Ubuntu Linux with Docker Engine natively installed and running.
    
- **Network Trigger:** A GitHub Webhook configured to send repository events (e.g., Issue creation, `@CodeSense` PR comments) directly to the EC2 instance's public IP/Domain.
    

## 3. Backend Framework & The API Gateway

- **Language:** Python 3.12+
    
- **Framework:** FastAPI
    
    - Acts as the primary listener for GitHub webhooks.
        
    - Initiates the asynchronous agentic workflow upon receiving a valid payload.
        
- **Data Validation:** Pydantic
    
    - Enforces strict type-checking on all JSON payloads passed between agents.
        

## 4. The Intelligence Layer

- **Models:** Frontier Open-Weights (e.g., DeepSeek Coder V3, Llama 3).
    
- **Provider:** OpenRouter or Together AI.
    
- **Abstraction Layer:** LiteLLM.
    
    - _Requirement:_ The system must use generic model string variables in the `.env` file (e.g., `CODER_MODEL="openrouter/deepseek/deepseek-coder"`) to allow instantaneous hot-swapping to proprietary models (GPT-5, Claude Opus) post-demo.
        

## 5. The "Sensory System" (MCP Integrations)

Agents interact with the outside world exclusively through the Model Context Protocol (MCP), acting as an MCP Client communicating with specialized servers.

- **GitHub MCP Server:** Uses the official `github/github-mcp-server` to read files, search the repository, commit code, and open Pull Requests.
    
- **Docker MCP Server:** Uses community/Docker-approved MCP servers to spin up isolated testing containers, execute build commands, and retrieve crash logs.
    

## 6. Core Orchestration: The A2A Cognitive Loop

- **Framework:** LangGraph
    
- **Architecture:** State Machine Graph with cyclic routing.
    

### Agent Roles & Workflows:

1. **The Hunter (Discovery Agent):**
    
    - Triggered by the webhook payload.
        
    - Uses the GitHub MCP to perform semantic audits of the repository.
        
    - Generates the `Target_Dossier`.
        
2. **The Coder (Synthesis Agent):**
    
    - Receives the `Target_Dossier`.
        
    - Synthesizes a fix and writes a failing unit test.
        
    - Outputs a `Git_Patch`.
        
3. **The Evaluator (Validation Agent):**
    
    - Receives the `Git_Patch`.
        
    - Uses the Docker MCP to spin up a container, apply the patch, and run the test suite.
        
    - **Routing Logic:**
        
        - _FAIL:_ Sends the stack trace (`Evaluator_Logs`) back to the Coder (Loop restarts).
            
        - _PASS:_ Uses the GitHub MCP to commit the code, push to a new branch, and open a PR.
            

## 7. Data Contracts (State Management)

The LangGraph shared state dictionary relies on strict Pydantic models to pass data between nodes.

### A. Hunter → Coder (`Target_Dossier`)

JSON

```
{
  "bug_id": "string",
  "primary_file": {
    "filepath": "string",
    "suspected_lines": [int, int]
  },
  "context_files": [
    {"filepath": "string", "relevance_summary": "string"}
  ],
  "risk_level": int, // 1-10
  "hunter_analysis": "string"
}
```

### B. Coder → Evaluator (`Git_Patch`)

JSON

```
{
  "target_branch": "string",
  "patch_content": "string", // standard unified diff format
  "test_command_to_run": "string" // e.g., "pytest tests/test_auth.py"
}
```

### C. Evaluator → Coder (`Evaluator_Logs` - On Failure)

JSON

```
{
  "status": "FAIL",
  "exit_code": int,
  "stack_trace": "string",
  "evaluator_feedback": "string" // e.g., "The patch introduced a circular import in file X."
}
```