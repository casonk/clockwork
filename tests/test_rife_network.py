"""The vendored RIFE network on small CPU tensors. Skipped where PyTorch is not installed."""

from __future__ import annotations

import pytest

torch = pytest.importorskip("torch")

from web.rife.ifnet_v4_25 import IFNet  # noqa: E402
from web.rife.warplayer import warp  # noqa: E402

SIZE = 64


def _grid() -> tuple:
    """The flow divisor and sampling grid, built as ``Interpolator`` builds them."""
    div = torch.tensor([(SIZE - 1) / 2, (SIZE - 1) / 2])
    line = torch.linspace(-1, 1, SIZE)
    across = line.view(1, 1, 1, SIZE).expand(1, 1, SIZE, SIZE)
    down = line.view(1, 1, SIZE, 1).expand(1, 1, SIZE, SIZE)
    return div, torch.cat([across, down], 1)


def test_warping_by_no_motion_returns_the_image():
    image = torch.rand(1, 3, SIZE, SIZE)
    out = warp(image, torch.zeros(1, 2, SIZE, SIZE), *_grid())
    assert torch.allclose(out, image, atol=1e-5)


def test_a_still_scene_stays_still():
    net = IFNet(1).eval()
    image = torch.full((1, 3, SIZE, SIZE), 0.25)
    with torch.inference_mode():
        features = net.encode(image)
        out = net(image, image, torch.full((1, 1, SIZE, SIZE), 0.5), *_grid(), features, features)
    # Whatever motion the untrained weights find, moving one flat colour changes nothing.
    assert out.shape == image.shape
    assert torch.allclose(out, image, atol=1e-5)


def test_the_ensemble_variant_is_refused():
    with pytest.raises(ValueError, match="ensemble"):
        IFNet(1, ensemble=True)
