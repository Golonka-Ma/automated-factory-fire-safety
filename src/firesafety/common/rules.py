"""Rule helpers shared by shells and deciders of both engines.


`mandatory_actions` and `violations` (PLAN §7.5) are added in phase P9.
"""

from firesafety.common.config import CriticalRules, MachineClassRules, MachineIndicators, Rules
from firesafety.common.enums import MachineClass
from firesafety.common.messages import MachineFeatures


def exceedance_with(
    features: MachineFeatures,
    class_rules: MachineClassRules,
    indicators: MachineIndicators,
    critical: CriticalRules,
) -> float:
    """Max over indicators of value / reference (PLAN §5.3.1).


    The reference is the base WARNING threshold of the machine class (no overload adaptation); `h2` uses the
    CRITICAL value. Missing values are skipped; the result is never below 0.
    """
    pairs: list[tuple[float | None, float | None]] = [
        (features.t_max, class_rules.t_max.warning),
        (features.dT_dt_max, indicators.dT_dt.warning),
        (features.o3, indicators.o3.warning),
        (features.co, indicators.co.warning),
        (features.smoke, indicators.smoke.warning),
        (features.i_leak, indicators.i_leak.warning),
        (features.phase_asymmetry, indicators.phase_asymmetry.warning),
        (features.h2, critical.h2),
    ]
    result = 0.0
    for value, reference in pairs:
        if value is None or not reference:
            continue
        result = max(result, value / reference)
    return result


def exceedance(features: MachineFeatures, rules: Rules, machine_class: MachineClass) -> float:
    """`exceedance_with` using the thresholds of `machine_class` from `rules`."""
    class_rules = rules.machine_classes[machine_class]
    return exceedance_with(features, class_rules, rules.machine_indicators, rules.critical)
