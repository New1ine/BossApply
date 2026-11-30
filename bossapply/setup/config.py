"""Small, independent onboarding preferences; no delivery-policy settings."""
import copy

DEFAULT_SETUP = {'welcome_seen': False, 'service_location': 'auto', 'manual_override': False,
                 'estimated_concurrency': 1, 'last_trial_context': ''}


def normalize_setup(value):
    if not isinstance(value, dict) or set(value) - set(DEFAULT_SETUP):
        raise ValueError('首次使用设置含未知字段')
    result = {**DEFAULT_SETUP, **copy.deepcopy(value)}
    for name in ('welcome_seen', 'manual_override'):
        if type(result[name]) is not bool:
            raise ValueError(f'{name} 必须是布尔值')
    if result['service_location'] not in ('auto', 'local', 'remote'):
        raise ValueError('请选择本机或远程服务')
    count = result['estimated_concurrency']
    if type(count) is not int or not 1 <= count <= 16:
        raise ValueError('估算并发必须为 1～16')
    if not isinstance(result['last_trial_context'], str) or len(result['last_trial_context']) > 64:
        raise ValueError('试跑上下文记录无效')
    return result
