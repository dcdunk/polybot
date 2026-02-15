.PHONY: install test lint run clean frontend-install frontend-build frontend-dev

install:
	pip install -e ".[dev]"

test:
	pytest tests/ -v

lint:
	ruff check src/ config/ tests/
	mypy src/ config/

run:
	python -m src.bot

clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name "*.pyc" -delete 2>/dev/null || true
	rm -rf *.egg-info dist build

frontend-install:
	cd frontend && npm install

frontend-build:
	cd frontend && npm run build

frontend-dev:
	cd frontend && npm run dev
