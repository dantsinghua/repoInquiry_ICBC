ARG REPO_RUNTIME=icbc-repo-runtime:20261120
FROM ${REPO_RUNTIME}
WORKDIR /opt/repo/app
COPY --chmod=0555 app /opt/repo/app
COPY --chmod=0444 source-manifest.json /opt/repo/source-manifest.json
ENV ICBC_LIBREOFFICE=/usr/bin/soffice
RUN python -B -c "from icbc_review.repo_nas_server import RepoApp, RepoWorker"
EXPOSE 18768
CMD ["/opt/venv/bin/python","-m","icbc_review.repo_nas_server","--host","0.0.0.0","--port","18768","--data-dir","/data","--auth-file","/run/secrets/admin.json","--template","/reference/initial.xls","--public-url","http://127.0.0.1:18768/repo"]
