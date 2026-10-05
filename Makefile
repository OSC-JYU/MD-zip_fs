CONTAINER_RUNTIME ?= podman
VERSION := 0.2
REPOSITORY := localhost/messydesk
IMAGE := md-zip_fs
LOCAL_IMAGE := $(REPOSITORY)/$(IMAGE):$(VERSION)

ifneq (,$(wildcard .env))
    include .env
    export
endif

build:
	$(CONTAINER_RUNTIME) build -t $(LOCAL_IMAGE) .

# Disk mode: MD_PATH is the MessyDesk root (the directory with data/), mounted at /md.
start:
	$(CONTAINER_RUNTIME) run -d --replace --name $(IMAGE) \
		-p 9004:9004 \
		-v $(MD_PATH)/data/:/md/data:Z \
		-e MD_PATH=/md \
		--restart unless-stopped \
		$(LOCAL_IMAGE)

stop:
	-$(CONTAINER_RUNTIME) stop $(IMAGE)
	-$(CONTAINER_RUNTIME) rm $(IMAGE)

restart: stop start

bash:
	$(CONTAINER_RUNTIME) exec -it $(IMAGE) bash

# The tests run in the service image (test/ is not copied into it).
test: build
	$(CONTAINER_RUNTIME) run --rm -e HOME=/tmp -e PYTHONUSERBASE=/tmp/pyuser -v $(CURDIR)/test:/app/test:ro,Z $(LOCAL_IMAGE) \
		sh -c "pip install -q --user httpx && python -m unittest -v test/test_api.py"
