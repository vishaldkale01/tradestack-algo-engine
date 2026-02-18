import numpy as np
from app.utils.math_utils import calculate_alma, calculate_zscore

def test_math_utils():
    print("[TEST] Verifying Math Utils...")
    
    # 1. Test Data: Artificial trend with noise
    data = np.linspace(100, 200, 100) + np.random.normal(0, 5, 100)
    
    # 2. Test ALMA
    print("[STEP 1] Testing ALMA...")
    alma_result = calculate_alma(data, window=9)
    assert len(alma_result) == len(data)
    assert np.isnan(alma_result[0]) # Warmup check
    assert not np.isnan(alma_result[-1]) # Result check
    print(f"[PASS] ALMA calculated. Last value: {alma_result[-1]:.2f}")
    
    # 3. Test Z-Score
    print("[STEP 2] Testing Z-Score...")
    z_result = calculate_zscore(data, window=20)
    assert len(z_result) == len(data)
    assert np.isnan(z_result[0])
    print(f"[PASS] Z-Score calculated. Last value: {z_result[-1]:.2f}")
    
    # 4. Logical Check for Z-Score
    # Create a massive spike
    spike_data = np.ones(50) * 100
    spike_data[-1] = 200 # Sudden jump
    z_spike = calculate_zscore(spike_data, window=20)
    print(f"[INFO] Z-Score on extreme spike (100 -> 200): {z_spike[-1]:.2f}")
    assert z_spike[-1] > 3.0 # Should be highly positive
    
    print("\n[DONE] Math Utils Verification Finished Successfully.")

if __name__ == "__main__":
    test_math_utils()
