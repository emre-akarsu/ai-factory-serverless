FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 FACTORY_MANIFEST=/app/app.json
WORKDIR /app
COPY --chown=65532:65532 factory/ factory/
COPY --chown=65532:65532 interoperability/ interoperability/
COPY --chown=65532:65532 app.json app.json
RUN mkdir /state && chown 65532:65532 /state
USER 65532:65532
EXPOSE 8180
CMD ["python", "-m", "factory.web", "--db", "/state/factory.sqlite", "--host", "0.0.0.0", "--port", "8180"]
