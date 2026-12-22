# GCP resource detection fixtures

Copied from `distributions/gcp-resource-detection/fixtures/` in the private `dash0hq/oss-internal` repository.
The layout of a scenario is described there.

Don't edit these files. Change the fixtures in `oss-internal` and copy them again.
To check for drift, diff this directory against the original.

`tests/test_gcp_fixtures.py` runs every scenario against the detection function, except `opt-out`: the distribution reads the variable where it adds the detector, not in the detection function.
