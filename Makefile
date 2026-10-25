PYTHON ?= python3
.PHONY: up down logs check-llm test eval

up:
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f app

check-llm:
	docker compose exec app python -m app.llm_check

test:
	$(PYTHON) -m unittest discover -s tests -v

eval:
	$(PYTHON) eval/run.py --offline
	$(PYTHON) eval/hotels.py
