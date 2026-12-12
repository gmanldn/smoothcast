"""Ordered composition of the optional audio processing stages (#6227). Pure: no I/O.

Each stage is its own module and emits its own filter fragment; this builder only owns the
order: downmix -> delay -> night -> parametric EQ -> speech clean-up
(noise reduction, de-esser, speech normaliser) -> dialogue compressor -> limiter, with the
limiter always last. Empty (neutral) stages emit nothing, so an all-default chain is empty.
"""
from __future__ import annotations

import dialogue_compressor
import noise_reduction
import parametric_eq
import speech_enhance

ORDER = ("downmix", "delay", "night", "eq", "speech", "compressor", "limiter")
LIMITER = dialogue_compressor.LIMITER


def _fragments(stage) -> list[str]:
    if not stage:
        return []
    if isinstance(stage, str):
        return [stage]
    return [str(part) for part in stage if part]


def compose(*, downmix=None, delay=None, night=None, eq=None, speech=None,
            compressor=None, limiter: bool = True) -> list[str]:
    """The ``-af`` chain in canonical order. The limiter is final and is only added when
    some other stage is active, so a neutral chain stays byte-identical to no processing."""
    stages = {"downmix": downmix, "delay": delay, "night": night, "eq": eq,
              "speech": speech, "compressor": compressor}
    chain = [part for name in ORDER[:-1] for part in _fragments(stages[name])]
    return chain + [LIMITER] if chain and limiter else chain


def from_settings(*, downmix=None, delay_filters=None, night=None, eq_name="flat", eq_custom=None,
                  eq_bypass=False, deess=0.0, normalise_peak=0.0, max_gain_db=12.0,
                  noise=0.0, noise_floor_db=-45.0, compressor=None, limiter: bool = True) -> list[str]:
    """Build the chain from raw module settings (validated by each module)."""
    return compose(downmix=downmix, delay=delay_filters, night=night,
                   eq=parametric_eq.filter_args(eq_name, eq_custom, eq_bypass),
                   speech=noise_reduction.filter_args(noise, noise_floor_db)
                   + speech_enhance.filter_args(deess, normalise_peak, max_gain_db),
                   compressor=dialogue_compressor.filter_args(compressor, limiter=False),
                   limiter=limiter)
