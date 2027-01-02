"""內建做法。匯入即登記；新的模組加在這裡。"""
from pipeline.invoices.strategies import items, names, numbers

__all__ = ["items", "names", "numbers"]
