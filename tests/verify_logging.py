import asyncio
from app.utils.logger import CustomLogger

async def test_logging_toggle():
    print("[TEST] Verifying Toggleable Logging...")
    
    # 1. Test Debug Disabled
    print("\n[STEP 1] Testing with DEBUG_MODE = False")
    logger = CustomLogger("TestComponent", debug_enabled=False)
    print("(You should NOT see a DEBUG log below)")
    logger.debug("THIS SHOULD BE HIDDEN")
    logger.mandatory("THIS SHOULD BE VISIBLE (MANDATORY)")
    logger.error("THIS SHOULD BE VISIBLE (ERROR)")
    
    # 2. Test Debug Enabled
    print("\n[STEP 2] Testing with DEBUG_MODE = True")
    logger.set_debug(True)
    print("(You SHOULD see a DEBUG log below)")
    logger.debug("THIS SHOULD BE VISIBLE (DEBUG)")
    
    print("\n[DONE] Logging Toggle Verification Finished.")

if __name__ == "__main__":
    asyncio.run(test_logging_toggle())
