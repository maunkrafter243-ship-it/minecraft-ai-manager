import asyncio
from collections import OrderedDict, deque

import aiohttp

import config


class Assistant:
    def __init__(self, http):
        self.http = http
        self.channel_histories = OrderedDict()
        self.lock = asyncio.Lock()

    async def answer(self, key, prompt):
        async with asyncio.timeout(90):
            async with self.lock:
                history = self.channel_histories.setdefault(key, deque(maxlen=6))
                self.channel_histories.move_to_end(key)
                if len(self.channel_histories) > 100:
                    self.channel_histories.popitem(last=False)
                message = {"role": "user", "content": prompt[:350]}
                system = {"role": "system", "content": (
                    "Ты помощник сервера Minecraft Aeronafftik. Отвечай кратко по-русски. "
                    "Помогай с Create, Create: Aeronautics, Sable и вопросами новичков. "
                    "Если не знаешь правила или сборку сервера, скажи об этом. "
                    "Не предлагай выполнять RCON-команды."
                )}
                payload = {
                    "messages": [system, *history, message],
                    "max_tokens": 160,
                    "chat_template_kwargs": {"enable_thinking": False},
                }
                async with self.http.post(
                    config.LLM_URL, json=payload, timeout=aiohttp.ClientTimeout(total=75)
                ) as response:
                    response.raise_for_status()
                    result = await response.json()
                answer = result["choices"][0]["message"]["content"]
                if not answer or not answer.strip():
                    raise ValueError("Пустой ответ llama.cpp")
                answer = answer.strip()[:400]
                history.extend((message, {"role": "assistant", "content": answer}))
                return answer
