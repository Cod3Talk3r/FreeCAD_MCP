class PipingCalculateParams(BaseModel):
    pipe_length: float = Field(description="Pipe length (m).")
    internal_diameter: float = Field(description="Internal diameter (m).")
    absolute_roughness: float = Field(description="Absolute roughness (m).")
    fluid_density: float = Field(description="Fluid density (kg/m3).")
    dynamic_viscosity: float = Field(description="Dynamic viscosity (Pa*s).")
    volumetric_flow_rate: float = Field(description="Volumetric flow rate (m3/s).")
    fluid_thermal_conductivity: Optional[float] = Field(default=None, description="Fluid thermal conductivity (W/m/K) for heat transfer.")
    specific_heat_capacity: Optional[float] = Field(default=None, description="Specific heat capacity (J/kg/K) for heat transfer.")
    inlet_temperature: Optional[float] = Field(default=None, description="Inlet temperature (K) for heat transfer.")
    wall_temperature: Optional[float] = Field(default=None, description="Wall temperature (K) for heat transfer.")
    workspace: Optional[str] = Field(default=None, description="Optional workspace path (unused, for contract parity).")


class PipingCalculateResult(BaseModel):
    ok: bool
    result: Optional[dict[str, Any]] = None
    error_code: Optional[str] = None
    error: Optional[str] = None
EOF