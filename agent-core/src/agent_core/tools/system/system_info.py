import shutil
import json


def get_disk_space(**arguments: object) -> str:
    """获取当前电脑的磁盘使用情况。"""

    # 获取磁盘总容量、已使用容量、剩余容量
    total, used, free = shutil.disk_usage("/")

    # 将字节转换为 GiB
    result = {
        "total_gib": round(total / 1024**3, 2),
        "used_gib": round(used / 1024**3, 2),
        "free_gib": round(free / 1024**3, 2)
    }

    # 将结果转换成 JSON 字符串返回给大模型
    return json.dumps(result, ensure_ascii=False)