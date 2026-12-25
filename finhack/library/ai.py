from finhack.library.config import Config
from runtime.constant import *
from openai import OpenAI
import os

class AI:
    def load_prompt(prompt_name):
        path=f"{BASE_DIR}/prompt/{prompt_name}"
        if os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as file:
                return file.read()
        return ""

    @staticmethod
    def _require_key(cfgAI, section):
        """api_key 为空就早点报错，别让 httpx 在发包前抛 'Illegal header value'。

        【2026-12-25】空 key 拼出来的 Authorization 头是 'Bearer '（带尾随空格），
        httpx 直接判非法 header → SDK 包成 APIConnectionError('Connection error.')，
        看起来像网络问题，实际是「没配密钥」。这里改成直说。
        """
        key = str(cfgAI.get('api_key') or '').strip()
        if not key:
            raise ValueError(
                'ai.conf 的 [%s] api_key 为空：先写入密钥再调用 LLM（项目脚本：'
                'script/set_ai_key.ps1）。空密钥会在 httpx 层报 Illegal header value，'
                '被 SDK 包成 Connection error，看起来像网络故障。' % section)
        return key

    def ChatGPT(prompt,model=""):
        cfgAI=Config.get_config('ai','chatgpt')
        
        if model=="":
            model=cfgAI['model']
        
        client = OpenAI(
            base_url=cfgAI['base_url'],
            api_key=AI._require_key(cfgAI,'chatgpt'),
            max_retries=int(cfgAI['max_retries'])
        )
        
        chat_completion = client.chat.completions.create(
            messages=[
                {
                    "role": "user",
                    "content": prompt,
                }
            ],
            model=model
        )
        return chat_completion.choices[0].message.content 


    def Kimi(prompt,model=""):
        cfgAI=Config.get_config('ai','kimi')
        
        if model=="":
            model=cfgAI['model']
        
        client = OpenAI(
            base_url=cfgAI['base_url'],
            api_key=AI._require_key(cfgAI,'kimi'),
            max_retries=int(cfgAI['max_retries'])
        )
        
        chat_completion = client.chat.completions.create(
            messages=[
                {
                    "role": "user",
                    "content": prompt,
                }
            ],
            model=model
        )
        return chat_completion.choices[0].message.content 