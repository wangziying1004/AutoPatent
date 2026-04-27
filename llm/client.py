import time
from typing import List, Optional, Tuple

import backoff
from openai import OpenAI, APIError, APITimeoutError, RateLimitError

import config


class LLMClient:
    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
    ):
        self.api_key = api_key or config.LLM_API_KEY
        self.base_url = base_url or config.LLM_BASE_URL
        self.model = model or config.LLM_MODEL
        if not self.api_key:
            raise ValueError("LLM_API_KEY 未配置，请检查 .env 文件")
        self.client = OpenAI(api_key=self.api_key, base_url=self.base_url)

    @backoff.on_exception(
        backoff.expo,
        (APIError, APITimeoutError, RateLimitError),
        max_tries=5,
        jitter=backoff.full_jitter,
    )
    def chat(
        self,
        messages: List[dict],
        temperature: float = 0.7,
        max_tokens: int = 4096,
        response_format: Optional[dict] = None,
    ) -> str:
        kwargs = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format is not None:
            kwargs["response_format"] = response_format
        resp = self.client.chat.completions.create(**kwargs)
        return resp.choices[0].message.content


_default_client: Optional[LLMClient] = None


def get_default_client() -> LLMClient:
    global _default_client
    if _default_client is None:
        _default_client = LLMClient()
    return _default_client


def get_response_from_llm(
    user_prompt: str,
    system_message: str = "",
    msg_history: Optional[List[dict]] = None,
    client: Optional[LLMClient] = None,
    temperature: float = 0.7,
    max_tokens: int = 4096,
) -> Tuple[str, List[dict]]:
    if client is None:
        client = get_default_client()
    if msg_history is None:
        msg_history = []

    messages = []
    if system_message:
        messages.append({"role": "system", "content": system_message})
    messages.extend(msg_history)
    messages.append({"role": "user", "content": user_prompt})

    text = client.chat(messages, temperature=temperature, max_tokens=max_tokens)

    new_history = msg_history + [
        {"role": "user", "content": user_prompt},
        {"role": "assistant", "content": text},
    ]
    return text, new_history


def get_batch_responses_from_llm(
    user_prompts: List[str],
    system_message: str = "",
    client: Optional[LLMClient] = None,
    temperature: float = 0.7,
    max_tokens: int = 4096,
    sleep_between: float = 0.0,
) -> List[str]:
    if client is None:
        client = get_default_client()
    results = []
    for prompt in user_prompts:
        text, _ = get_response_from_llm(
            prompt,
            system_message=system_message,
            client=client,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        results.append(text)
        if sleep_between > 0:
            time.sleep(sleep_between)
    return results
