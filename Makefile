SOURCEDIR     = nbs
DSTDIR = _nbs
ACTIVE_NBS    = $(shell python3 scripts/tutorials_tools.py list-active)
.PHONY: purge generate execute sphinx build setup check-deps preview render

purge:
	@echo "\nRemoving all files that are not notebooks on '$(SOURCEDIR)'...\n"
	find $(SOURCEDIR) -type f ! -name "*.ipynb" -delete

generate:
	@echo "\n\nGenerating active tutorials notebooks to '$(DSTDIR)'...\n"
	rm -rf $(DSTDIR)
	jupyter nbconvert $(ACTIVE_NBS) --to notebook --output-dir $(DSTDIR)

execute:
	@echo "\n\nExecuting active tutorials notebooks under '$(DSTDIR)'...\n"
	jupyter nbconvert $(DSTDIR)/*.ipynb --execute --inplace

build: purge generate render

setup-quarto:
	curl -LO https://www.quarto.org/download/latest/quarto-linux-amd64.deb
	sudo dpkg -i quarto-linux-amd64.deb
	rm quarto-linux-amd64.deb

setup:
	pip install -r requirements.txt && pip install -r requirements-dev.txt;

preview:
	quarto preview .

render:
	quarto render .
	python3 scripts/tutorials_tools.py write-redirects _site
	python3 scripts/tutorials_tools.py enhance-seo _site
	python3 scripts/tutorials_tools.py verify _site

check-deps:
	@which python
	@python --version
	@python -c "import kornia;print('Kornia version: ', kornia.__version__)"
	@python -c "import torch;print('Pytorch version: ', torch.__version__)"
	@python -c "import torchvision;print('Pytorch vision version: ', torchvision.__version__)"
	@python -c "import cv2;print('OpenCV version: ', cv2.__version__)"
	@python -c "import kornia_rs;print('Kornia-rs version: ', kornia_rs.__version__)"
	@python -c "import kornia_moons;print('Kornia-moons imported OK')"
