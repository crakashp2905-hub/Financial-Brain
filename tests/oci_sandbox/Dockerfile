FROM python:3.13.5-slim

RUN mkdir -p /opt/financial-brain-sandbox /sandbox/inputs /sandbox/scratch
COPY src/financial_brain/research/sandbox_worker.py /opt/financial-brain-sandbox/sandbox_worker.py
COPY tests/oci_sandbox/sandbox_probe.py /usr/local/lib/python3.13/site-packages/sandbox_probe.py

USER 65534:65534
