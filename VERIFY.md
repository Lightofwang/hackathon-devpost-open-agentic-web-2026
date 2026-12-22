# VERIFY.md — worker verification gate

- tests: exit=0 Ran 31 tests in 2.021s  OK
- server start: python3 -m uvicorn app.main:app --host 127.0.0.1 --port 51033
- health /api/health: 200 OK
- homepage /: status=200 bytes=28632 title='AgentBazaar — 开放智能体集市与信任注册表' (snapshot: verify-homepage.html)
- screenshot: verify-homepage.png (ok)
- screenshot published to docs/screenshot-home.png (hub card)
- COVERAGE.md: present, 0 incomplete item(s)
- README.md: stale-state markers none

Result: PASS (2026-12-22T07:14:35.538280+00:00)
