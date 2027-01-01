# VERIFY.md — worker verification gate

- tests: exit=0 Ran 59 tests in 7.308s  OK
- public-deploy safety: ok
- server start: python3 -m uvicorn app.main:app --host 127.0.0.1 --port 33511
- health /api/health: 200 OK
- homepage /: status=200 bytes=64438 title='AgentBazaar — 开放智能体集市与信任注册表' (snapshot: verify-homepage.html)
- screenshot: regenerated, byte-identical to docs/screenshot-home.png (homepage unchanged; no file change to publish)
- endpoint GET /api/health: in OpenAPI ok
- endpoint GET /api/agents: in OpenAPI ok
- endpoint POST /api/agents: in OpenAPI ok
- endpoint GET /api/agents/{agent_id}: in OpenAPI ok
- endpoint POST /api/agents/{agent_id}/invoke: in OpenAPI ok
- endpoint GET /api/discover: in OpenAPI ok
- endpoint POST /api/runs: in OpenAPI ok
- endpoint GET /api/runs/{run_id}: in OpenAPI ok
- COVERAGE.md: present, 0 incomplete item(s)
- README.md: stale-state markers none
- README.md: approved-style violations none

Result: PASS (2027-01-01T02:28:32.730589+00:00)
