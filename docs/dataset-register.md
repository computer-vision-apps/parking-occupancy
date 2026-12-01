# Dataset Register

This register records every image dataset evaluated or used in this project, its license, attribution requirements, and privacy notes. Raw datasets and model weights are never committed to the repository.

## 1. PKLot (Parking Lot Database) — Used

- **Source page:** [UFPR VRI Parking Lot Database](https://web.inf.ufpr.br/vri/databases/parking-lot-database/)
- **Archive URL:** `https://www.inf.ufpr.br/vri/databases/PKLot.tar.gz` (4,898,276,304 bytes)
- **Archive SHA-256:** `e89bbc1dc735298c478688d50c7a682fb3b0076a87b6634923132709f2d2fa9b` (verified locally on 2026-11-30)
- **Publisher:** Vision, Robotics and Imaging Laboratory (VRI), Department of Informatics, Federal University of Paraná (UFPR)
- **License:** Creative Commons Attribution 4.0 International ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/))
- **Required citation:**
  > Almeida, P., Oliveira, L. S., Silva Jr, E., Britto Jr, A., & Koerich, A. (2015). PKLot – A robust dataset for parking lot classification. *Expert Systems with Applications*, 42(11), 4937–4949.
- **Allowed use:** Any use, adaptation, and redistribution with proper attribution under CC BY 4.0 (note: the dataset webpage also requests citing the 2015 paper when publishing results).
- **Redistribution:** Permitted under CC BY 4.0 with attribution. Only small vetted sample images (without readable license plates or identifiable faces) are packaged for local/demo walkthroughs, alongside a download script that verifies the full archive SHA-256.
- **Contents & privacy:** 12,417 1280×720 JPEG images with per-space XML annotations across three camera views (`PUCPR`, `UFPR04`, `UFPR05`) in `Sunny`, `Cloudy`, and `Rainy` conditions. High-angle overhead CCTV perspective; readable license plates and people are inspected and blurred before publishing any sample visual or failure case.

## 2. CNRPark+EXT — Evaluated, Not Used

- **Source page:** [CNRPark+EXT](http://cnrpark.it/)
- **Publisher:** Visual Information Processing Laboratory (ISTI-CNR, Pisa, Italy)
- **License:** Open Data Commons Open Database License ([ODbL v1.0](https://opendatacommons.org/licenses/odbl/1-0/))
- **Decision:** Skipped in favor of PKLot alone. PKLot already covers multi-lot cross-camera testing and sunny/cloudy/rainy weather conditions under CC BY 4.0 with full-image space polygons, avoiding ODbL v1.0 share-alike obligations.

## 3. Synthetic Regression Clips — Used for Deterministic Tests Only

- **Source:** Generated locally by [tools/fixture.py](../tools/fixture.py)
- **Source Author:** Repository original procedural artwork (MIT License)
- **License:** MIT
- **Allowed use & redistribution:** Unrestricted under MIT.
- **Purpose:** Deterministic CI unit tests, video smoothing transition delay checks, and failure recovery regression tests (never presented as real-world accuracy).
