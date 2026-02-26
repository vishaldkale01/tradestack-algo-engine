import os
import json
import asyncio
import google.generativeai as genai
from datetime import datetime
from typing import Tuple, Dict, Any

class AIValidator:
    """
    Acts as a 'Senior Trader' using Gemini API to validate signals.
    """
    def __init__(self, api_key: str = None):
        self.api_key = api_key or os.getenv("GEMINI_API_KEY")
        if self.api_key:
            genai.configure(api_key=self.api_key)
            self.model = genai.GenerativeModel('gemini-1.5-flash')
        else:
            self.model = None

    async def validate_signal(self, context: Dict[str, Any]) -> Tuple[bool, str]:
        """
        Validates a signal using LLM.
        Returns (is_approved, reason).
        """
        if not self.model:
            return True, "No API Key configured. Defaulting to GO."

        # Prepare Prompt with Chain-of-Thought
        prompt = f"""
        Act as a professional high-frequency {context.get('instrument', 'Bank Nifty')} scalper with 15 years of experience.
        Your task is to provide a final 'Veto' or 'Approval' for an incoming trade signal.

        ### SIGNAL DATA:
        {json.dumps(context.get('signal_data', {}), indent=2)}

        ### MARKET CONTEXT (Index):
        - Current Symbol: {context.get('instrument', 'BANKNIFTY')}
        - ADX (14): {context.get('adx', 'N/A')} (Value > 25 suggests strong trend)
        - PCR (Put-Call Ratio): {context.get('pcr', 'N/A')} (Rising PCR > 1.2 is Bullish, Falling PCR < 0.8 is Bearish)
        - PCR 5-min Trend: {context.get('pcr_trend', 'N/A')}
        - 5m EMA Bias: {context.get('ema_bias_5m', 'N/A')} (Price vs EMA21)

        ### RECENT CANDLES (1-minute):
        {json.dumps(context.get('recent_candles', []), indent=2)}

        ### ANALYSIS GUIDELINES:
        1. **Volatility Filter**: If ADX < 20, suggest NO_GO unless it's a clear range breakout.
        2. **Counter-Trend Check**: If signal is BUY_CALL but PCR is falling sharply or below 0.7, be extremely cautious (NO_GO preferred).
        3. **Pattern Integrity**: Analyze if the 'Pattern' reported matches the candle shapes in 'Recent Candles'.
        4. **Multi-Timeframe**: Prioritize signals that align with 5m EMA Bias.

        ### RESPONSE FORMAT:
        Reply ONLY with valid JSON.
        {{
            "thought_process": "Brief step-by-step reasoning (Chain-of-Thought)",
            "verdict": "GO" or "NO_GO",
            "reason": "concise explanation for the trader logs",
            "confidence": 1-10
        }}

        Be conservative. It is better to miss a good trade than to enter a bad one in a choppy market.
        """

        try:
            # Run in thread/executor if the library isn't fully async
            # or use async generate_content if available
            response = await asyncio.to_thread(
                self.model.generate_content, 
                prompt,
                generation_config=genai.types.GenerationConfig(
                    response_mime_type="application/json"
                )
            )
            
            res_json = json.loads(response.text)
            verdict = res_json.get("verdict", "NO_GO")
            reason = res_json.get("reason", "Unknown AI reason")
            
            return verdict == "GO", reason
            
        except Exception as e:
            print(f"[REPLAY] AI Validation Error: {e}")
            return True, f"AI Error: {str(e)}. Defaulting to GO."
