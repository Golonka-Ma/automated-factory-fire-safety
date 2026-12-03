"""Rule helpers shared by shells and deciders of both engines.
`mandatory_actions` and `violations` (PLAN §7.5) are added in phase P9.
"""

from firesafety.common.config import Rules
from firesafety.common.enums import MachineClass
from firesafety.common.messages import MachineFeatures


def exceedance(features: MachineFeatures, rules: Rules, machine_class: MachineClass) -> float:
    """Max over indicators of value / reference (PLAN §5.3.1).

    The reference is the base WARNING threshold of the machine class (no overload adaptation); `h2` uses the
    CRITICAL value. Missing values are skipped; the result is never below 0.
    """

    ind = rules.machine_indicators
    pairs: list[tuple[float | None, float | None]] = [
        (features.t_max, rules.machine_classes[machine_class].t_max.warning),
        (features.dT_dt_max, ind.dT_dt.warning),
        (features.o3, ind.o3.warning),
        (features.co, ind.co.warning),
        (features.smoke, ind.smoke.warning),
        (features.i_leak, ind.i_leak.warning),
        (features.phase_asymmetry, ind.phase_asymmetry.warning),
        (features.h2, rules.critical.h2),
    ]
    result = 0.0
    for value, reference in pairs:
        if value is None or not reference:
            continue
        result = max(result, value / reference)
    return result
