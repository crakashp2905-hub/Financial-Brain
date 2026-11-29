FROM python:3.13.5-slim@sha256:4c2cf9917bd1cbacc5e9b07320025bdb7cdf2df7b0ceaccb55e9dd7e30987419

RUN mkdir -p /opt/financial-brain-sandbox /sandbox/inputs /sandbox/scratch
COPY src/financial_brain/research/sandbox_worker.py /opt/financial-brain-sandbox/sandbox_worker.py
COPY tests/oci_sandbox/sandbox_probe.py /usr/local/lib/python3.13/site-packages/sandbox_probe.py

USER 65534:65534
