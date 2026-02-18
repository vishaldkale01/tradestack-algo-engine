import numpy as np
from scipy.ndimage import convolve1d
from typing import Union, List

def calculate_alma(series: Union[np.ndarray, List[float]], window: int = 9, offset: float = 0.85, sigma: float = 6.0) -> np.ndarray:
    """
    Arnaud Legoux Moving Average (ALMA).
    Superior to EMA/SMA for reducing lag while maintaining smoothness.
    """
    if isinstance(series, list):
        series = np.array(series)
    
    if len(series) < window:
        return np.full_like(series, np.nan)

    m = offset * (window - 1)
    s = window / sigma
    
    # Calculate Gaussian weights
    weights = np.exp(-((np.arange(window) - m) ** 2) / (2 * (s ** 2)))
    weights /= weights.sum()
    
    # Apply convolution (Moving Window)
    # Mode 'reflect' or 'constant' can be used for padding, 
    # but for trading we usually want nan for the warmup period.
    alma = np.full_like(series, np.nan)
    
    # Manual rolling window to ensure we don't look ahead
    for i in range(window - 1, len(series)):
        window_slice = series[i - window + 1 : i + 1]
        alma[i] = np.sum(window_slice * weights[::-1]) # weights are reversed because slice is [early -> late]
        
    return alma

def calculate_zscore(series: Union[np.ndarray, List[float]], window: int = 20) -> np.ndarray:
    """
    Calculates the rolling Z-Score (Standard Score) for the series.
    Formula: (x - rolling_mean) / rolling_std
    """
    if isinstance(series, list):
        series = np.array(series)
        
    if len(series) < window:
        return np.full_like(series, np.nan)
    
    zscores = np.full_like(series, np.nan)
    
    for i in range(window - 1, len(series)):
        window_slice = series[i - window + 1 : i + 1]
        mean = np.mean(window_slice)
        std = np.std(window_slice)
        
        if std != 0:
            zscores[i] = (series[i] - mean) / std
        else:
            zscores[i] = 0.0
            
    return zscores
