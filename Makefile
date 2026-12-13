.PHONY: install dev test run seed lint clean

install:
	python3 -m pip install -r requirements.txt

dev:
	python3 -m pip install -e ".[dev]"

test:
	python3 -m pytest -q

run:
	python3 -m uao.cli serve

seed:
	python3 -m uao.cli seed

lint:
	python3 -m compileall -q src

clean:
	rm -rf data .pytest_cache build dist *.egg-info
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
