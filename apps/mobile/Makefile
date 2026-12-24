# Android and iPhone app. Run from the repository root as `make -C apps/mobile <target>`.
# Needs the Flutter SDK on PATH and the generated API client (`make contracts` at the root).
FLUTTER ?= flutter
DART ?= dart
CLIENT := ../../packages/contracts/dist/dart/pubspec.yaml

.PHONY: help get brand check format run build-android build-android-release build-ios build-ios-release

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  %-22s %s\n", $$1, $$2}'

$(CLIENT):
	@echo "The generated API client is missing. Run 'make contracts' at the repository root first." && exit 1

get: $(CLIENT) ## Fetch packages
	$(FLUTTER) pub get

brand: get ## Copy name, colours, logos and app icon from packages/brand
	$(DART) run tool/sync_brand.dart

format: ## Format the code
	$(DART) format .

check: brand ## Format check, analysis and tests
	$(DART) format --output none --set-exit-if-changed .
	$(FLUTTER) analyze --fatal-infos
	$(FLUTTER) test

run: brand ## Run on a connected phone or emulator (API_BASE_URL=http://10.0.2.2:8080/api for a local backend)
	$(FLUTTER) run $(if $(API_BASE_URL),--dart-define=API_BASE_URL=$(API_BASE_URL))

build-android: brand ## Debug APK. Not a store build: the identifier is a placeholder
	$(FLUTTER) build apk --debug

build-android-release: brand ## Unsigned release APK to sign and install by hand (BUILD_NUMBER must rise with every build)
	$(FLUTTER) build apk --release $(if $(BUILD_NUMBER),--build-number=$(BUILD_NUMBER))

build-ios: brand ## iPhone simulator build, no signing (macOS only)
	$(FLUTTER) build ios --simulator --debug

build-ios-release: brand ## Release build for a real iPhone, unsigned: signing waits for the Apple account (macOS only)
	$(FLUTTER) build ios --release --no-codesign $(if $(BUILD_NUMBER),--build-number=$(BUILD_NUMBER))
