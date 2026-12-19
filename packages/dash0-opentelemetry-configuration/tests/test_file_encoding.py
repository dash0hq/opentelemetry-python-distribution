from pathlib import Path

import pytest
from opentelemetry.configuration import ConfigurationError, load_config_file


def test_a_non_utf8_configuration_file_raises_configuration_error(
    tmp_path: Path,
) -> None:
    config_file: Path = tmp_path / "otel-config.yaml"
    content = (
        'file_format: "1.0"\n'
        "resource:\n"
        "  attributes:\n"
        "    - name: city\n"
        '      value: "café"\n'
    )
    config_file.write_bytes(content.encode("latin-1"))

    with pytest.raises(ConfigurationError) as caught:
        load_config_file(str(config_file))

    message = str(caught.value)
    assert str(config_file) in message
    assert "utf-8" in message
