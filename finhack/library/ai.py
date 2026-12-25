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
    def _cfg(section):
        """取 ai.conf 的某一段；段名不存在就直说，别让后面 cfgAI['model'] 抛 KeyError。

        【2026-12-25】框架是按段名取配置的：ChatGPT 读 [chatgpt]，Kimi 读 [kimi]。
        用户把段改名成 [MiniMax] 时，Config.get_config 返回 {}（不抛错），
        后面 `cfgAI['model']` 才炸成 KeyError: 'model' —— 看着像代码坏了，其实只是段名不对。
        """
        cfg = Config.get_config('ai', section)
        if not cfg:
            sections = Config.get_section_list('ai')
            raise ValueError(
                'ai.conf 里没有 [%s] 段（现有段：%s）。框架按段名取配置：'
                '非 GPT 端点（MiniMax / moonshot 等 OpenAI 兼容服务）请把配置写在 [kimi] 段里。'
                % (section, '、'.join(sections) if sections else '无'))
        return cfg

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
                '被 SDK 包成 Connection error，看起来像网络故障。'
                '（驾驶舱「因子挖掘」的方法下拉框要与配置段对上：'
                '[chatgpt] 段配 GPT 方法、[kimi] 段配 Kimi 方法——'
                '密钥若写在另一段，把方法选成对应的那一项。）' % section)
        return key

    def ChatGPT(prompt,model=""):
        cfgAI=AI._cfg('chatgpt')
        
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
        cfgAI=AI._cfg('kimi')
        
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