import os
import json
import websockets
from dotenv import load_dotenv
from alpaca.common.enums import BaseURL
from alpaca.data.enums import DataFeed, CryptoFeed

from helpers.logger import logger

load_dotenv()

# Alpaca API key ID and secret
API_KEY = os.getenv("MS_ALPACA_API_KEY")
API_SECRET = os.getenv("MS_ALPACA_API_SECRET")


def get_wss_url(asset='stock') -> str:
    """
    Get the WebSocket URL for the asset.

    https://docs.alpaca.markets/docs/streaming-market-data#connection
    https://docs.alpaca.markets/docs/real-time-stock-pricing-data
    https://docs.alpaca.markets/docs/real-time-crypto-pricing-data

    Inputs:
    - asset (str): The asset to track, either 'stock' or 'crypto'.

    Returns:
    - str: The WebSocket URL for the asset.
    """
    baseURL = BaseURL.MARKET_DATA_STREAM.value
    if asset == 'stock':
        return baseURL + "/v2/" + DataFeed.IEX.value
    elif asset == 'crypto':
        return baseURL+"/v1beta3/crypto/"+CryptoFeed.US.value
    else:
        return None

async def test_socket(url = "wss://stream.data.sandbox.alpaca.markets/v1beta3/crypto/us") -> bool:
    """
    Test the connection to the WebSocket client.
    
    Returns:
        bool: True if the connection is successful, False otherwise.
    """
    
    async with websockets.connect(url) as ws:
        await ws.send(json.dumps({'action': 'auth', 'key': API_KEY, 'secret': API_SECRET}))
        response = await ws.recv()
        logger.debug(f"Response: {response}")
        # if the response is successful, then listen to the stream
        if json.loads(response)[0]["T"] == 'success':
            await ws.send(json.dumps({'action': 'subscribe', 'bars': ["XTZ/USD"] }))
            response = await ws.recv()
            logger.debug(f"Response: {response}")
            response_dict = json.loads(response)[0]
            if response_dict["T"] == 'success':
                return True
            else:
                logger.warning(f"Failed to subscribe to the stream: {response_dict['msg']}")
                return False
        else:
            return False