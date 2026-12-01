FROM python:3.15-slim AS build

RUN pip install --no-cache-dir uv

WORKDIR /src
COPY . /src

RUN uv build --all-packages --out-dir /wheels

# The [pinned] extra gives the injected tree the support-library versions the
# distribution is validated against, as every build of an injected tree does.
RUN pip install --no-cache-dir --target /dash0 --find-links /wheels 'dash0-opentelemetry[pinned]'

RUN cp /dash0/dash0/opentelemetry/injector/sitecustomize.py /dash0/sitecustomize.py \
 && cp /dash0/dash0/opentelemetry/injector/all-dependencies.txt /dash0/all-dependencies.txt

FROM busybox:1.38
COPY --from=build /dash0 /dash0
