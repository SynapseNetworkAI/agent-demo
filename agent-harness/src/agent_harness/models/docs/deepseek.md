### 问: 2 + 3 等于多少？
```json

{
  "id": "12788440-5934-4fef-8a77-d523d2b62a0c",
  "choices": [
    {
      "finish_reason": "stop",
      "index": 0,
      "logprobs": null,
      "message": {
        "content": "2 + 3 等于 **5**。",
        "refusal": null,
        "role": "assistant",
        "annotations": null,
        "audio": null,
        "function_call": null,
        "tool_calls": null
      }
    }
  ],
  "created": 1797768498,
  "model": "deepseek-flash",
  "object": "chat.completion",
  "metadata": null,
  "moderation": null,
  "service_tier": null,
  "system_fingerprint": "73542ed2c8053d571c85d712aa4ac397",
  "usage": {
    "completion_tokens": 10,
    "prompt_tokens": 12,
    "total_tokens": 22,
    "completion_tokens_details": null,
    "prompt_tokens_details": {
      "audio_tokens": null,
      "cache_write_tokens": null,
      "cached_tokens": 0,
      "image_tokens": null,
      "text_tokens": null
    },
    "prompt_cache_hit_tokens": 0,
    "prompt_cache_miss_tokens": 12
  }
}
```
### 问：北京温度是多少
```json
{
  "id": "729a6494-a7aa-4e9e-af5d-0473d4ead93e",
  "choices": [
    {
      "finish_reason": "length",
      "index": 0,
      "logprobs": null,
      "message": {
        "content": "我无法实时获取北京的当前温度。建议你打开联网搜索功能，或查看天气应用/网站（如中国天气网、墨迹天气等）",
        "refusal": null,
        "role": "assistant",
        "annotations": null,
        "audio": null,
        "function_call": null,
        "tool_calls": null
      }
    }
  ],
  "created": 1797770894,
  "model": "deepseek-flash",
  "object": "chat.completion",
  "metadata": null,
  "moderation": null,
  "service_tier": null,
  "system_fingerprint": "73542ed2c8053d571c85d712aa4ac397",
  "usage": {
    "completion_tokens": 32,
    "prompt_tokens": 8,
    "total_tokens": 40,
    "completion_tokens_details": null,
    "prompt_tokens_details": {
      "audio_tokens": null,
      "cache_write_tokens": null,
      "cached_tokens": 0,
      "image_tokens": null,
      "text_tokens": null
    },
    "prompt_cache_hit_tokens": 0,
    "prompt_cache_miss_tokens": 8
  }
}
```

### 问：北京现在气温多少 
开启 deepseek_web_search
```json
{
  "id": "77349b3c-7c48-4547-a8d5-0273d273d0e2",
  "choices": [
    {
      "finish_reason": "stop",
      "index": 0,
      "logprobs": null,
      "message": {
        "content": "北京当前气温约为 **3°C 至 4°C**。\n\n根据北京首都国际机场 2026 年 3 月 2 日的天气记录，夜间至清晨时段气温维持在 **3°C 至 4°C** 左右。当天伴有轻雾或霾，体感较冷。",
        "refusal": null,
        "role": "assistant",
        "annotations": null,
        "audio": null,
        "function_call": null,
        "tool_calls": null,
        "server_tool_calls": [
          {
            "index": 0,
            "calls": [
              {
                "index": 0,
                "id": "srvtoolu_s_00_3794c7efa6044e7e857e14859a6ee583",
                "type": "deepseek_web_search",
                "kind": "search",
                "action": {
                  "type": "search",
                  "queries": [
                    "北京现在气温多少度 2026年32011荆门市东宝区发生的3.0级地震 2026年3月2日 北京 气温"
                  ]
                },
                "status": "completed",
                "sources": [
                  {
                    "type": "url",
                    "url": "http://h5.zuimeitianqi.com/page/zh/today.html?indexCode=12&lan%253&nameId&space=A1&oriId=P2&source=zm&citycode=&cityCode=&nameId=&picType=6&docId=&cityId=01010101#1",
                    "title": "北京市今日天气",
                    "snippet": "北京市\n3月02日 星期一\n小雨\n- -3℃ 体感温度\n- 86% 湿度\n- 2 km ...\n- 100% 云量\n- -3℃ 阴影体感温度\n- 1027 hPa 气压\n- 3级 西南风 阵风\n- 1 mm 降水量",
                    "site_name": "最美天气",
                    "site_icon": "https://cdn.deepseek.com/site-icons/zuimeitianqi.com",
                    "published_at": null
                  },
                  {
                    "type": "url",
                    "url": "https://lishi.tianqi.com/beijing/202603.html#1",
                    "title": "北京历史天气",
                    "snippet": "#### 当前位置：天气网历史天气查询北京历史天气\n# 北京历史天气\n- 15℃平均高温4℃平均低温\n- 27℃极端高温\n- -3℃极端低温\n日期\n最高气温\n最低气温\n天气\n风向\n- 2026-03-02 星期一 10℃ 2℃ 轻度雾霾 南风 2级",
                    "site_name": "历史天气查询网",
                    "site_icon": "https://cdn.deepseek.com/site-icons/tianqi.com",
                    "published_at": null
                  },
                  {
                    "type": "url",
                    "url": "https://yandex.az/pogoda/en-US/details/day-8?lat=39.901849&lon=116.391441&lang=en&lang=ru&via=ms#1",
                    "title": "Weather in Beijing. Sunday, 2 March — Yandex Weather",
                    "snippet": "# Weather on 2 March, Sunday — Beijing\n#### Air\nmorning: +6°, overcast, Feels like 1.\nday: +12°, overcast, Feels like 7.\nevening: +8°, overcast, Feels like 4.\nnight: +5°, overcast, Feels like 1.\nmorning: 43%\nday: 28%\nevening: 38%\nnight: 47%",
                    "site_name": "Яндекс",
                    "site_icon": "https://cdn.deepseek.com/site-icons/yandex.az",
                    "published_at": null
                  }
                ]
              }
            ]
          }
        ]
      }
    }
  ],
  "created": 1797771910,
  "model": "deepseek-flash",
  "object": "chat.completion",
  "metadata": null,
  "moderation": null,
  "service_tier": null,
  "system_fingerprint": "73542ed2c8053d571c85d712aa4ac397",
  "usage": {
    "completion_tokens": 77,
    "prompt_tokens": 2970,
    "total_tokens": 3047,
    "completion_tokens_details": null,
    "prompt_tokens_details": {
      "audio_tokens": null,
      "cache_write_tokens": null,
      "cached_tokens": 0,
      "image_tokens": null,
      "text_tokens": null
    },
    "prompt_cache_hit_tokens": 0,
    "prompt_cache_miss_tokens": 2970,
    "server_tool_use": {
      "tool_search": 1,
      "tool_fetch": 0,
      "tool_image_search": 0
    }
  }
}
```
### 问:磁盘剩余空间多少
```json

{
  "id": "58f8a5d1-6666-4da6-b84c-dd9d824a101c",
  "choices": [
    {
      "finish_reason": "tool_calls",
      "index": 0,
      "logprobs": null,
      "message": {
        "content": "我来帮您查询磁盘空间。",
        "refusal": null,
        "role": "assistant",
        "annotations": null,
        "audio": null,
        "function_call": null,
        "tool_calls": [
          {
            "id": "call_00_oASJSRvbNepCoHZ6kCDy3554",
            "function": {
              "arguments": "{}",
              "name": "get_disk_space"
            },
            "type": "function",
            "index": 0
          }
        ],
        "reasoning_content": "The user is asking about their disk remaining space. I should call the get_disk_space function."
      }
    }
  ],
  "created": 1797777609,
  "model": "deepseek-flash",
  "object": "chat.completion",
  "metadata": null,
  "moderation": null,
  "service_tier": null,
  "system_fingerprint": "73542ed2c8053d571c85d712aa4ac397",
  "usage": {
    "completion_tokens": 50,
    "prompt_tokens": 1299,
    "total_tokens": 1349,
    "completion_tokens_details": {
      "accepted_prediction_tokens": null,
      "audio_tokens": null,
      "reasoning_tokens": 20,
      "rejected_prediction_tokens": null,
      "text_tokens": null
    },
    "prompt_tokens_details": {
      "audio_tokens": null,
      "cache_write_tokens": null,
      "cached_tokens": 128,
      "image_tokens": null,
      "text_tokens": null
    },
    "prompt_cache_hit_tokens": 128,
    "prompt_cache_miss_tokens": 1171
  }
}

```