#!/usr/bin/env bash
# Download the sample papers used during development (arXiv; not redistributed in this repo).
set -euo pipefail
cd "$(dirname "$0")"
curl -fsSL -o attention-is-all-you-need.pdf https://arxiv.org/pdf/1706.03762v7
curl -fsSL -o vision-transformer.pdf        https://arxiv.org/pdf/2010.11929v2
echo "Downloaded: $(ls *.pdf | tr '\n' ' ')"
