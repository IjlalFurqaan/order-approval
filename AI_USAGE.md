# AI usage

**Tool:** Claude Code (Claude Opus 5.5).

**How it was used:** I provided Claude with the assignment PDF and a detailed implementation prompt outlining the architecture, project structure, module responsibilities and expected behaviour. I directed the implementation, reviewed the generated code and tests, and refined the solution based on the assignment requirements and identified edge cases.

**Where it helped**
- Translating the implementation plan into FastAPI modules, database models, services and background workers.
- Implementing boilerplate, ERP integration and test cases.
- Exploring failure scenarios and validating concurrency and retry behaviour.

**What checking its first draft turned up**
- SQLAlchemy typing errors due to differences between the installed 2.1 version and its 2.0 assumptions.
- Docker Compose image configuration issues.

**Where I corrected or rejected its output**
- Refined implementation details to align with the intended architecture and separation of concerns.
- Corrected ERP timeout handling to distinguish uncertain outcomes from actual failures.
- Reviewed and challenged duplicate prevention, retry restrictions, row locking and worker coordination.
- Removed six safeguards individually and verified that the corresponding tests failed.

Checked later with Docker: docker compose up, make test, and killing the worker while it was sending. This also found two input bugs, now fixed and tested.