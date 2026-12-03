"""Standalone piping and heat-transfer calculation adapter.

Pure Python (standard library only). No FreeCAD, no NumPy/SciPy, no
external fluid-property databases. Stateless, deterministic.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List


def _finite_positive(name: str, value: Any) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError("%s must be a finite number." % name)
    if not math.isfinite(v):
        raise ValueError("%s must be a finite number." % name)
    if v <= 0.0:
        raise ValueError("%s must be positive." % name)
    return v


def _finite(name: str, value: Any) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError("%s must be a finite number." % name)
    if not math.isfinite(v):
        raise ValueError("%s must be a finite number." % name)
    return v


def _colebrook(f: float, re: float, eps_d: float) -> float:
    """Residual of Colebrook-White: 1/sqrt(f) + 2*log10(eps/3.7 + 2.51/(Re*sqrt(f))) = 0."""
    inv = 1.0 / math.sqrt(f)
    return inv + 2.0 * math.log10(eps_d / 3.7 + 2.51 / (re * math.sqrt(f)))


def compute_piping(
    length: float,
    diameter: float,
    roughness: float,
    density: float,
    viscosity: float,
    flow_rate: float,
    # heat transfer optional
    conductivity: float = None,
    specific_heat: float = None,
    t_inlet: float = None,
    t_wall: float = None,
    colebrook_max_iter: int = 1000,
    colebrook_tol: float = 1e-12,
) -> Dict[str, Any]:
    # Validate hydraulic inputs.
    L = _finite_positive("pipe_length", length)
    D = _finite_positive("internal_diameter", diameter)
    eps = _finite_positive("absolute_roughness", roughness)
    rho = _finite_positive("fluid_density", density)
    mu = _finite_positive("dynamic_viscosity", viscosity)
    Q = _finite_positive("volumetric_flow_rate", flow_rate)

    warnings: List[str] = []
    # Geometry sanity: roughness relative to diameter.
    if eps / D >= 1.0:
        raise ValueError("absolute_roughness must be less than internal_diameter.")

    area = math.pi * (D / 2.0) ** 2
    V = Q / area
    Re = rho * V * D / mu
    eps_d = eps / D

    # Friction factor.
    transitional = False
    if Re < 2300.0:
        regime = "laminar"
        f = 64.0 / Re
    elif Re > 4000.0:
        regime = "turbulent"
        # Initial guess (Haaland) for bounded iteration.
        f = 1.0 / (-1.8 * math.log10((eps_d / 3.7) ** 1.11 + 6.9 / Re)) ** 2
        converged = False
        for _ in range(colebrook_max_iter):
            new_f = 1.0 / (-2.0 * math.log10(eps_d / 3.7 + 2.51 / (Re * math.sqrt(f)))) ** 2
            if abs(new_f - f) <= colebrook_tol * max(1.0, f):
                f = new_f
                converged = True
                break
            f = new_f
        if not converged:
            raise RuntimeError("colebrook_non_convergence")
    else:
        regime = "transitional"
        transitional = True
        # Compute both; report laminar value as a documented fallback but warn.
        f_lam = 64.0 / Re
        f = f_lam
        warnings.append(
            "Flow is in the transitional regime (2300 <= Re <= 4000). "
            "Neither the laminar (64/Re) nor the turbulent (Colebrook-White) "
            "correlation is fully reliable here; the reported friction factor "
            "uses the laminar value as a conservative documented fallback."
        )

    dp = f * (L / D) * (rho * V * V / 2.0)
    dp_per_m = dp / L

    result: Dict[str, Any] = {
        "units": {
            "length": "m", "internal_diameter": "m", "absolute_roughness": "m",
            "fluid_density": "kg/m3", "dynamic_viscosity": "Pa*s",
            "volumetric_flow_rate": "m3/s", "velocity": "m/s",
            "reynolds_number": "dimensionless", "darcy_friction_factor": "dimensionless",
            "pressure_drop": "Pa", "pressure_gradient": "Pa/m",
        },
        "hydraulics": {
            "pipe_length_m": L,
            "internal_diameter_m": D,
            "absolute_roughness_m": eps,
            "fluid_density_kg_m3": rho,
            "dynamic_viscosity_pa_s": mu,
            "volumetric_flow_rate_m3_s": Q,
            "mean_velocity_m_s": V,
            "reynolds_number": Re,
            "flow_regime": regime,
            "transitional": transitional,
            "darcy_friction_factor": f,
            "friction_factor_method": "laminar_64_over_Re" if regime == "laminar"
                else ("colebrook_white" if regime == "turbulent" else "laminar_fallback_transitional"),
            "pressure_drop_pa": dp,
            "pressure_gradient_pa_per_m": dp_per_m,
            "friction_factor_convention": "Darcy (not Fanning); f_Darcy = 4 * f_Fanning",
        },
        "warnings": warnings,
        "assumptions": [
            "Incompressible, single-phase, steady, fully developed flow.",
            "Darcy-Weisbach with Darcy friction factor.",
            "Colebrook-White solved by deterministic fixed-point iteration (Haaland seed).",
            "Laminar/turbulent thresholds at Re=2300/4000; transitional explicitly flagged.",
        ],
    }

    # Heat transfer (optional, only if all four provided).
    ht_inputs = [conductivity, specific_heat, t_inlet, t_wall]
    if any(x is not None for x in ht_inputs):
        if any(x is None for x in ht_inputs):
            raise ValueError("heat transfer requires conductivity, specific_heat, inlet_temperature, and wall_temperature together.")
        k = _finite_positive("fluid_thermal_conductivity", conductivity)
        cp = _finite_positive("specific_heat_capacity", specific_heat)
        Tin = _finite("inlet_temperature", t_inlet)
        Tw = _finite("wall_temperature", t_wall)
        if not math.isfinite(Tin) or not math.isfinite(Tw):
            raise ValueError("temperatures must be finite.")
        if Tin == Tw:
            raise ValueError("inlet_temperature and wall_temperature must differ.")

        Pr = cp * mu / k
        # Dittus-Boelter applicability: Re in [10000, 1.2e5? commonly 1e4-1.2e5], Pr in [0.7, 160].
        # We enforce documented common range: Re >= 10000, Pr in [0.7, 160].
        if Re < 10000.0:
            raise ValueError("Dittus-Boelter requires Re >= 10000; got %.6g." % Re)
        if Pr < 0.7 or Pr > 160.0:
            raise ValueError("Dittus-Boelter requires 0.7 <= Pr <= 160; got %.6g." % Pr)

        # Heating vs cooling exponent.
        if Tw > Tin:
            n = 0.4  # heating
            mode = "heating"
        else:
            n = 0.3  # cooling
            mode = "cooling"
        Nu = 0.023 * (Re ** 0.8) * (Pr ** n)
        h = Nu * k / D
        # Constant wall temperature model: Q = m_dot * cp * (Tw - Tin) * (1 - exp(-h*P*L/(m_dot*cp)))
        # where P = pi*D (perimeter), m_dot = rho*Q.
        m_dot = rho * Q
        P = math.pi * D
        NTU = h * P * L / (m_dot * cp)
        Qht = m_dot * cp * (Tw - Tin) * (1.0 - math.exp(-NTU))
        Tout = Tw - (Tw - Tin) * math.exp(-NTU)

        result["heat_transfer"] = {
            "fluid_thermal_conductivity_w_m_k": k,
            "specific_heat_capacity_j_kg_k": cp,
            "inlet_temperature_k": Tin,
            "wall_temperature_k": Tw,
            "temperature_mode": mode,
            "prandtl_number": Pr,
            "nusselt_number": Nu,
            "convective_heat_transfer_coefficient_w_m2_k": h,
            "dittus_boelter_exponent_n": n,
            "dittus_boelter_applicability": "Re>=10000, 0.7<=Pr<=160, fully developed turbulent flow",
            "mass_flow_rate_kg_s": m_dot,
            "heat_transfer_rate_w": Qht,
            "outlet_temperature_k": Tout,
            "model": "constant_wall_temperature_lumped (NTU = h*pi*D*L/(m_dot*cp))",
        }
        result["units"].update({
            "fluid_thermal_conductivity": "W/m/K", "specific_heat_capacity": "J/kg/K",
            "inlet_temperature": "K", "wall_temperature": "K",
            "prandtl_number": "dimensionless", "nusselt_number": "dimensionless",
            "convective_heat_transfer_coefficient": "W/m2/K", "heat_transfer_rate": "W",
            "outlet_temperature": "K",
        })
        result["assumptions"].append(
            "Constant wall temperature along pipe; fully developed turbulent flow; "
            "Dittus-Boelter with n=0.4 heating, n=0.3 cooling."
        )

    return result


def piping_calculate(params: dict) -> dict:
    """Entry point used by the runner."""
    try:
        return {"ok": True, "result": compute_piping(
            length=params.get("pipe_length"),
            diameter=params.get("internal_diameter"),
            roughness=params.get("absolute_roughness"),
            density=params.get("fluid_density"),
            viscosity=params.get("dynamic_viscosity"),
            flow_rate=params.get("volumetric_flow_rate"),
            conductivity=params.get("fluid_thermal_conductivity"),
            specific_heat=params.get("specific_heat_capacity"),
            t_inlet=params.get("inlet_temperature"),
            t_wall=params.get("wall_temperature"),
        )}
    except (ValueError, RuntimeError) as exc:
        code = str(exc)
        if code == "colebrook_non_convergence":
            return {"ok": False, "error_code": "colebrook_non_convergence", "error": "Colebrook-White did not converge within the iteration limit."}
        return {"ok": False, "error_code": "invalid_input", "error": str(exc)}
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "error_code": "calculation_error", "error": str(exc)}
