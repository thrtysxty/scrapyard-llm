---
name: tool-fixture
description: Reproduce failed agent, MCP server, or external API tool runs offline using deterministic success, timeout, and malformed JSON fixtures while tracing retries. Use when debugging flaky agent loops, MCP servers, OAuth or webhook handlers, retry logic, or idempotency bugs without hitting live endpoints.
---

# Tool Fixture

Debug failing agent loops, MCP servers, and API integrations offline by swapping live external calls with deterministic fixtures and proving retry safety.

## When to Use

- Reproducing a failed or looped agent run without making live API requests
- Testing MCP servers, OAuth proxies, or marketplace sync clients against timeouts and broken payloads
- Verifying that retries do not duplicate writes or leak live network traffic

## Steps

1. Inspect the failing tool call, trace, or error log and work on a clean copy or isolated test harness without modifying production configs.

2. Replace the target external tool or HTTP client boundary with three deterministic offline fixtures:

   - **Success fixture:** Valid minimal response matching the expected schema.
   - **Timeout fixture:** Simulated timeout or socket hang exceeding the client deadline.
   - **Malformed JSON fixture:** Truncated JSON, wrong top-level type, or missing required keys.

3. Add a hard network guard (mock socket, local stub transport, or blocked outbound hook) so any attempt to reach a live external host fails immediately.

4. Execute the failing flow against all three fixtures and record a structured retry trace (attempt number, payload hash, side-effect write count, and exit state).

5. Verify the acceptance check and fix any retry amplification, duplicate mutation, or unhandled parse crash.

## Acceptance Check

- **Primary assertion:** Zero duplicate writes occur across retries, and zero live external requests escape the fixture boundary.
- Attach the exact replay command and observed retry trace for all three fixtures.
- If a check cannot be performed in the current environment, mark it `UNAVAILABLE` with the exact reason.

## Gotchas

- Never point a retry test at a live staging or production endpoint; even read endpoints can mask idempotency bugs in write paths.
- Test malformed JSON with HTTP 200 status codes as well as 5xx responses, because many proxies return HTML error pages with 200 or 502.
