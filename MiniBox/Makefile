PYTHON ?= python3
.PHONY: all test check unit lab install clean
all: check
check:
	$(PYTHON) -m compileall -q minibox.py lab.py minibox minibox_web tests/unit benchmarks
unit: check
	$(PYTHON) -m unittest discover -s tests/unit
lab:
	$(PYTHON) lab.py
test: unit
	bash tests/run_all.sh
install:
	sudo install -d /opt/minibox
	sudo cp -r minibox.py lab.py minibox minibox_web web scripts tests benchmarks /opt/minibox/
	printf '%s\n' '#!/usr/bin/env bash' 'cd /opt/minibox || exit 1' 'exec python3 minibox.py "$$@"' | sudo tee /usr/local/bin/minibox >/dev/null
	sudo chmod 0755 /usr/local/bin/minibox
clean:
	$(PYTHON) -c "import pathlib; [p.unlink() for p in pathlib.Path('.').glob('**/__pycache__/*.pyc')]"
