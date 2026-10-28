PYTHON ?= python3
.PHONY: up down logs check-llm test eval encrypt-secrets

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

# age устанавливается только на машине подготовки сдачи, не в runtime приложения.
encrypt-secrets:
	age -r age1932fu7f70rwyfhaxflyfszz4gf6avxwc95wc0yjwm6zns9tspycqpgdnc0 -o secrets.env.age .env
