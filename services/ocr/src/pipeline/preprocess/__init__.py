"""Preprocessing in stages: each decides whether a page needs its step, and the runner keeps track of where points go."""
from pipeline.preprocess.context import PageContext, PreparedPage
from pipeline.preprocess.runner import STAGES, Stage, prepare

__all__ = ["STAGES", "PageContext", "PreparedPage", "Stage", "prepare"]
