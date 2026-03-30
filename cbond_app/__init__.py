"""项目对外暴露的最小公共接口。

当前包主要供 Streamlit 应用内部使用，因此这里只导出最常用的配置对象和
默认数据路径，避免外部代码直接依赖内部实现细节。
"""

from .analysis import AnalysisConfig
from .data import DEFAULT_DATA_PATH
from .pricer import PricingKernelConfig, run_mr_proxy_pricer

__all__ = ["AnalysisConfig", "DEFAULT_DATA_PATH", "PricingKernelConfig", "run_mr_proxy_pricer"]