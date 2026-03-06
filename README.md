# CodeSense

## The Architectural Pillars

- MCP (Model Context Protocol): The "Sensory System." It provides standardized access to the local file system, GitHub API, and Docker logs.

- RAG (Retrieval-Augmented Generation): The "Long-term Memory." It indexes the repo so agents understand dependencies across files.

- A2A (Agent-to-Agent): The "Cognitive Loop." The Hunter, Coder, and Evaluator pass messages and JSON payloads to solve the task.

### 1. The Hunter (Discovery Agent)

- Primary Tool: MCP-Search & RAG.

- Role: Performs a semantic audit. It doesn't just look for "todo" comments; it queries the Vector DB for patterns like "vulnerable authentication patterns" or "resource leaks."

- Output: A "Target Dossier" (JSON) containing:

  - The specific line/file of the bug.

  - Related files (discovered via RAG).

  - Risk Level (1-10).

### 2. The Coder (Synthesis Agent)

 - Primary Tool: MCP-Write & A2A.

 - Role: Receives the dossier. It uses the RAG context to ensure the fix is "thread-safe" or follows the project's specific coding style.

 - Self-Correction: If the Evaluator sends back an error, the Coder updates its prompt with the error log and attempts a rewrite.

 - Output: A Git Patch and a Unit Test specifically designed to fail before the fix and pass after.

### 3. The Evaluator (Validation Agent)

 - Primary Tool: MCP-Docker & GitHub API.

 - Role: The Gatekeeper. It spins up a Docker container (via MCP) to run the build.

 - Logic:

   - FAIL: Sends the stack trace back to the Coder (A32A Loop).

   - PASS: Commits the code, pushes the branch, and opens the Pull Request with an AI-generated summary of the fix.

 - Output: A verified GitHub Pull Request Link.