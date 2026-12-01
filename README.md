# Cloud Sandbox — public distribution

This repository is the public distribution channel for Cloud Sandbox. It contains the versioned package used by the self-starting installer in independent GitHub repositories.

The development source remains separate. Only reviewed, tested snapshots are published here. The distribution branch is `main`; the installed version is recorded in `VERSION.json`.

## Start here

Read [START_HERE_RU.md](START_HERE_RU.md) for the Russian installation guide. The same guide is included in the package so a new AI agent can install it without previous conversation history.

Recommended installation method:

1. Create a new, empty target GitHub repository.
2. Add the single workflow file [.github/workflows/cloud-sandbox-bootstrap.yml](.github/workflows/cloud-sandbox-bootstrap.yml) to the target repository's `main` branch.
3. Configure the target repository's `CLOUD_SANDBOX_INSTALL_TOKEN` secret with the minimum permissions specified in the guide.
4. Save the workflow file. GitHub Actions starts the bootstrap automatically; use Actions → Run workflow if a manual start is needed.
5. Review the installation Pull Request and merge it only after inspecting its diff.
6. Confirm the full install by running **Cloud sandbox - First install and readiness check** and checking the published `sandbox-results/` branch.

The installer reads the package from this public repository, validates file paths and SHA-256 values, compares the installed manifest, preserves independent user changes, and proposes all installation/update changes through a separate branch and Pull Request. It does not write directly to the target repository's `main`.

## Current package

- Version: see [VERSION.json](VERSION.json)
- Installation and update instructions: [docs/AUTO_INSTALL_RU.md](docs/AUTO_INSTALL_RU.md)
- AI copy/paste instruction: [INSTALL_PROMPT_FOR_AI_RU.txt](INSTALL_PROMPT_FOR_AI_RU.txt)
- Manual ZIP fallback: [docs/TEMPLATE_SETUP_RU.md](docs/TEMPLATE_SETUP_RU.md)

The initial publication is a release candidate. Do not consider an installation production-ready until the target repository's full setup workflow completes successfully.

## Important boundaries

- This repository is a distribution mirror, not a place to store tasks, browser sessions, site keys, passwords, database configuration or test results.
- Each installed sandbox must use its own repository secrets and browser-profile encryption key.
- Installing the sandbox core does not deploy PHP files to a website or configure MySQL. Those are separate operations requiring explicit setup and permission.
- The private development repository is not made public by publishing this mirror.
