# VERIFY.md — worker verification gate

- tests: exit=0 Ran 26 tests in 1.524s  OK
- server start: python3 -m uvicorn app.main:app --host 127.0.0.1 --port 49245
- health /api/health: 200 OK
- homepage /: status=200 bytes=28098 title='AgentBazaar — 开放智能体集市与信任注册表' (snapshot: verify-homepage.html)
- screenshot: skipped (no headless browser on this machine)
- endpoint GET /api/health: in OpenAPI ok
- endpoint GET /api/agents: in OpenAPI ok
- endpoint POST /api/agents: in OpenAPI ok
- endpoint GET /api/agents/{agent_id}: in OpenAPI ok
- endpoint POST /api/agents/{agent_id}/invoke: in OpenAPI ok
- endpoint GET /api/discover: in OpenAPI ok
- endpoint POST /api/runs: in OpenAPI ok
- endpoint GET /api/runs/{run_id}: in OpenAPI ok
- COVERAGE.md: present, 0 incomplete item(s)

Result: PASS (2026-12-18T07:43:47.379927+00:00)
