# Llama Server desktop app.  make run | test | shots | deb | clean
VERSION := $(shell sed -n 's/^__version__ = "\(.*\)"/\1/p' llama_xui/__init__.py)
APP_ID  := dev.llamaxui.LlamaServer
PKG     := llama-xui
DEB     := dist/$(PKG)_$(VERSION)_all.deb
STAGE   := build/$(PKG)_$(VERSION)

.PHONY: run test shots deb clean lint-desktop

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

# Screenshots of every tab from WebKitGTK, with the service faked. Output: build/shots/
shots:
	python3 -W ignore tests/ui_shots.py $(ARGS)

lint-desktop:
	desktop-file-validate packaging/$(APP_ID).desktop

deb: lint-desktop
	rm -rf $(STAGE) && mkdir -p $(STAGE)/DEBIAN dist
	install -d $(STAGE)/usr/bin $(STAGE)/usr/lib/llama-xui $(STAGE)/usr/share/applications \
	  $(STAGE)/usr/share/icons/hicolor/scalable/apps $(STAGE)/usr/share/doc/$(PKG)
	install -m 755 bin/llama-xui $(STAGE)/usr/bin/llama-xui
	cp -r llama_xui $(STAGE)/usr/lib/llama-xui/
	find $(STAGE)/usr/lib/llama-xui -name __pycache__ -prune -exec rm -rf {} +
	find $(STAGE)/usr/lib/llama-xui -type d -exec chmod 755 {} + && find $(STAGE)/usr/lib/llama-xui -type f -exec chmod 644 {} +
	install -m 644 packaging/$(APP_ID).desktop $(STAGE)/usr/share/applications/$(APP_ID).desktop
	install -m 644 llama_xui/static/favicon.svg $(STAGE)/usr/share/icons/hicolor/scalable/apps/$(APP_ID).svg
	find $(STAGE) -type d -exec chmod 755 {} +
	install -m 644 packaging/copyright $(STAGE)/usr/share/doc/$(PKG)/copyright
	install -m 644 README.md $(STAGE)/usr/share/doc/$(PKG)/README.md
	sed 's/@VERSION@/$(VERSION)/' packaging/control.in > $(STAGE)/DEBIAN/control
	install -m 755 packaging/prerm $(STAGE)/DEBIAN/prerm
	dpkg-deb --root-owner-group --build $(STAGE) $(DEB)
	@echo built $(DEB)

clean:
	rm -rf build dist .dev
