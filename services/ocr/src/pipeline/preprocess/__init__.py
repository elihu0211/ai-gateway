"""分階段前處理：每階段決定頁面是否需要其步驟，runner 追蹤點的去向。"""
from pipeline.preprocess.context import PageContext, PreparedPage
from pipeline.preprocess.runner import STAGES, Stage, prepare

__all__ = ["STAGES", "PageContext", "PreparedPage", "Stage", "prepare"]
