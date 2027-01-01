"""Bounded, mode-specific request contracts. No arbitrary paths or shell arguments."""
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator


class BaseConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    n_skus: int = Field(default=6, ge=1, le=100)
    n_dcs: int = Field(default=2, ge=1, le=4)
    seed: int = Field(default=42, ge=0, le=2**32 - 1001)
    weeks: int = Field(default=12, ge=4, le=24)
    time_limit: float = Field(default=5, ge=.1, le=120)
    mip_gap: float = Field(default=.03, ge=0, le=.25)


class IndependentConfig(BaseConfig):
    mode: Literal["independent"] = "independent"


class NetworkConfig(BaseConfig):
    mode: Literal["network"] = "network"
    n_regions: int = Field(default=3, ge=1, le=6)
    exclusive: bool = True


class DynamicConfig(NetworkConfig):
    mode: Literal["dynamic"] = "dynamic"
    weeks: int = Field(default=4, ge=1, le=12)
    horizons: list[Annotated[int, Field(ge=1, le=8)]] = Field(
        default_factory=lambda: [1, 4], min_length=1, max_length=4)
    zone_holding: float = Field(default=.06, ge=0, le=100)
    upstream_holding: float = Field(default=.02, ge=0, le=100)
    relax_future: bool = False

    @model_validator(mode="after")
    def check_horizons(self):
        if len(set(self.horizons)) != len(self.horizons) or max(
                self.horizons) > self.weeks:
            raise ValueError(
                "Horizons must be unique and no longer than the evaluation period"
            )
        if self.n_skus * self.n_dcs * self.n_regions * max(
                self.horizons) > 12000:
            raise ValueError("Scenario exceeds the API model-size limit")
        return self


class StrategyStudyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    mode: Literal["strategy_study"] = "strategy_study"
    n_skus: int = Field(default=30, ge=1, le=200)
    weeks: int = Field(default=12, ge=1, le=12)
    seed: int = Field(default=42, ge=0, le=2**32 - 1001)
    capacities: list[Literal[80, 100, 120]] = Field(
        default_factory=lambda: [80, 100, 120], min_length=1, max_length=3)
    time_limit: float = Field(default=5.0, ge=.1, le=120.0)
    mip_gap: float = Field(default=.05, ge=0, le=.25)
    relax_future: bool = True

    @model_validator(mode="after")
    def check_study(self):
        if len(set(self.capacities)) != len(self.capacities):
            raise ValueError("Capacities must be unique")
        if self.n_skus * self.weeks * len(self.capacities) > 7200:
            raise ValueError("Strategy study exceeds the API model-size limit")
        return self


ScenarioConfig = Annotated[Union[IndependentConfig, NetworkConfig,
                                 DynamicConfig, StrategyStudyConfig],
                           Field(discriminator="mode")]


class SubmitJob(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    config: ScenarioConfig
