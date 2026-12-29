# Llama Server desktop app.  make run | test | smoke | shots | deb | rpm | arch | install | clean
VERSION := $(shell sed -n 's/^__version__ = "\(.*\)"/\1/p' llama_xui/__init__.py)
APP_ID  := dev.llamaxui.LlamaServer
PKG     := llama-xui
DEB     := dist/$(PKG)_$(VERSION)_all.deb
STAGE   := build/$(PKG)_$(VERSION)
SRC     := llm-server-xui-$(VERSION)
TARBALL := dist/$(SRC).tar.gz
LIB     := $(DESTDIR)/usr/lib/llama-xui
# How this copy is installed: deb, rpm, arch or source. The app reads it to know how it can be updated.
PKGTYPE := source

.PHONY: run test smoke shots install uninstall deb rpm arch tarball clean lint-desktop screenshot version notes

# Development copy: own app id, port and config/state dirs (./.dev), so it runs beside the installed app.
# It does NOT write the live service's files, but its Start/Restart/Stop buttons control the REAL llama-server.
run:
	@echo "Development copy (app id $(APP_ID).Dev, port 27185, data in ./.dev)."
	@echo "NOTE: the server buttons control the real llama-server service."
	LLAMA_XUI_DEV=1 LLAMA_XUI_APP_ID=$(APP_ID).Dev LLAMA_XUI_PORT=27185 \
	LLAMA_XUI_CONFIG_DIR=$(CURDIR)/.dev/config LLAMA_XUI_STATE_DIR=$(CURDIR)/.dev/state \
	LLAMA_XUI_LIB=$(CURDIR) ./bin/llama-xui $(ARGS)

test:
	python3 -m unittest discover -s tests -t . -v

# Drives the real window, with service control faked. Needs a display. Settings go in a new folder in /tmp and the port
# and app id are its own, so several can run at once.
smoke:
	d=$$(mktemp -d /tmp/llama-xui-smoke.XXXXXX) && \
	port=$$(python3 -c "import socket; s = socket.socket(); s.bind(('127.0.0.1', 0)); print(s.getsockname()[1])") && \
	LLAMA_XUI_DEV=1 LLAMA_XUI_APP_ID=dev.llamaxui.Smoke$$$$ LLAMA_XUI_PORT=$$port \
	LLAMA_XUI_CONFIG_DIR=$$d/c LLAMA_XUI_STATE_DIR=$$d/s PYTHONPATH=. timeout 180 python3 -W ignore tests/gui_smoke.py

# Screenshots of every tab from WebKitGTK, with the service faked. Output: build/shots/
shots:
	python3 -W ignore tests/ui_shots.py $(ARGS)

# docs/screenshot.webp for the README, rendered with sample data (needs python3-pil)
screenshot:
	python3 -W ignore tests/ui_shots.py --only readme --width 1180 --height 800 --out build/shots
	python3 -c "from PIL import Image; Image.open('build/shots/readme.png').convert('RGB').save('docs/screenshot.webp', quality=90, method=6)"

version:
	@echo $(VERSION)

# This version's section of the changelog: the release notes, which the app shows before updating
notes:
	@awk '/^## /{p=($$2=="$(VERSION)");next} p' CHANGELOG.md

lint-desktop:
	desktop-file-validate packaging/$(APP_ID).desktop

# Every package is made from this. The paths are fixed: the systemd drop-in and the sudoers rule refer to them.
install:
	install -d $(LIB)/llama_xui/static $(LIB)/llama_xui/defaults
	install -Dm755 bin/llama-xui $(DESTDIR)/usr/bin/llama-xui
	install -m 644 llama_xui/*.py $(LIB)/llama_xui/
	install -m 644 llama_xui/static/* $(LIB)/llama_xui/static/
	install -m 644 llama_xui/defaults/* $(LIB)/llama_xui/defaults/
	install -m 755 packaging/removal-check $(LIB)/removal-check
	echo $(PKGTYPE) > $(LIB)/package-type && chmod 644 $(LIB)/package-type
	install -Dm644 packaging/$(APP_ID).desktop $(DESTDIR)/usr/share/applications/$(APP_ID).desktop
	install -Dm644 llama_xui/static/favicon.svg $(DESTDIR)/usr/share/icons/hicolor/scalable/apps/$(APP_ID).svg

# Only for a copy put there with "make install"; packages are removed with the package manager
uninstall:
	test "$$(cat $(LIB)/package-type)" = source
	$(LIB)/removal-check
	rm -rf $(LIB)
	rm -f $(DESTDIR)/usr/bin/llama-xui $(DESTDIR)/usr/share/applications/$(APP_ID).desktop \
	  $(DESTDIR)/usr/share/icons/hicolor/scalable/apps/$(APP_ID).svg

deb: lint-desktop
	rm -rf $(STAGE) && mkdir -p $(STAGE)/DEBIAN dist
	$(MAKE) --no-print-directory install DESTDIR=$(STAGE) PKGTYPE=deb
	install -d $(STAGE)/usr/share/doc/$(PKG)
	install -m 644 packaging/copyright README.md CHANGELOG.md $(STAGE)/usr/share/doc/$(PKG)/
	find $(STAGE) -type d -exec chmod 755 {} +
	sed 's/@VERSION@/$(VERSION)/' packaging/control.in > $(STAGE)/DEBIAN/control
	install -m 755 packaging/prerm $(STAGE)/DEBIAN/prerm
	dpkg-deb --root-owner-group --build $(STAGE) $(DEB)
	@echo built $(DEB)

# The source archive the rpm and Arch packages are built from; attached to each release
tarball:
	mkdir -p dist
	tar --exclude=__pycache__ --owner=0 --group=0 --transform 's,^,$(SRC)/,' -czf $(TARBALL) \
	  Makefile LICENSE README.md CHANGELOG.md bin docs llama_xui packaging tests

rpm: tarball
	rm -rf build/rpm && mkdir -p build/rpm/SOURCES
	cp $(TARBALL) build/rpm/SOURCES/
	sed 's/@VERSION@/$(VERSION)/' packaging/llama-xui.spec.in > build/rpm/llama-xui.spec
	rpmbuild -bb --define '_topdir $(CURDIR)/build/rpm' build/rpm/llama-xui.spec
	cp build/rpm/RPMS/noarch/$(PKG)-$(VERSION)-1.noarch.rpm dist/

dist/PKGBUILD: tarball
	sed -e 's/@VERSION@/$(VERSION)/' -e "s/@SHA256@/$$(sha256sum $(TARBALL) | cut -d' ' -f1)/" packaging/PKGBUILD.in > $@

arch: dist/PKGBUILD
	rm -rf build/arch && mkdir -p build/arch
	cp dist/PKGBUILD $(TARBALL) build/arch/
	cd build/arch && PKGDEST=$(CURDIR)/dist PKGEXT=.pkg.tar.zst makepkg --force --nodeps

clean:
	rm -rf build dist .dev
