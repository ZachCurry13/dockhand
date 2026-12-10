# shortcut: needs the .venv from README "Developing"; plain python3 lacks PyYAML on most desktops
test:
	.venv/bin/python -m unittest discover -s tests

build: test
	mkdir -p dist
	python3 -c "import zipapp; zipapp.create_archive('src', 'dist/dockhand.pyz', '/usr/bin/env python3', 'dockhand.__main__:main', filter=lambda p: '__pycache__' not in p.parts)"
	cd dist && sha256sum dockhand.pyz > SHA256SUMS

.PHONY: test build
