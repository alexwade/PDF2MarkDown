#!/usr/bin/env bash
# Download the sample papers used to test pdf2myst. All are CC BY 4.0 (verified on the
# publisher's page); they are downloaded, not redistributed in this repo.
set -euo pipefail
cd "$(dirname "$0")"
get() { echo "→ $1"; curl -fsSL -o "$1" "$2"; }

# arXiv 2611.36610 — Bayesian Neural Factor Copula Model for Spatial Data (stat; equation-heavy)
get spatial-copula.pdf             https://arxiv.org/pdf/2611.36610v1
# arXiv 2611.34610 — Stochastic Failure Dynamics in a Model Peptidoglycan Mesh (physics/biology; figures)
get peptidoglycan-mesh.pdf         https://arxiv.org/pdf/2611.34610v1
# arXiv 2611.38580 — Robustness and Performance of Linear Solvers for Cardiovascular FSI (tables)
get cardiovascular-fsi-solvers.pdf https://arxiv.org/pdf/2611.38580v1
# PLOS Comput Biol, doi:10.1371/journal.pcbi.1014947 — Epidemic reproduction numbers in spatial networks
get epidemic-spatial-networks.pdf  "https://journals.plos.org/ploscompbiol/article/file?id=10.1371/journal.pcbi.1014947&type=printable"
