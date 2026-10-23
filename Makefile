.PHONY: up down logs check-llm

up:
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f app

check-llm:
	docker compose exec app python -m app.llm_check
