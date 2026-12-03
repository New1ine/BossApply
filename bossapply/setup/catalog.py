"""Pinned downloadable versions and separately scoped evaluation evidence."""
import copy

DEVICE = {'system': 'Windows 11', 'cpu': 'i7-12650H', 'ram_gib_approx': 32,
          'gpu': 'RTX 4060 Laptop', 'vram_mib': 8188, 'backend': 'Ollama 0.40.19',
          'scope': 'this PC only; no other device or remote-service validation'}
REPORT = 'docs/local-model-testing-2026-11-28.md'


def _candidate(name, digest, size, params, family, cold, median, valid, semantic):
    evidence = {'source': REPORT, 'date': '2026-11-28', 'device': copy.deepcopy(DEVICE),
                'input_scope': '旧实验虚构档案及合成规则，不代表用户求职标准；旧提示与评分'}
    return {'name': name, 'digest': digest, 'download_bytes': size, 'quantization': 'Q4_K_M',
            'parameters': params, 'effective_bits': [4.5, 5.5], 'family': family,
            'reason': '已有部署及实测记录，可供手动试用；筛选质量未通过，不作为质量推荐',
            'runnable': {**evidence, 'status': 'observed_on_recorded_device'},
            'speed': {**evidence, 'status': 'measured', 'cold_seconds': cold,
                      'short_jd_median_seconds': median, 'context_tokens': [16384, 32768]},
            'quality': {**evidence, 'status': 'not_passed', 'schema_quote_valid': valid,
                        'synthetic_semantics_correct': semantic, 'human_labeled_real_jd_count': 0}}


CANDIDATES = [
    _candidate('qwen3.5:4b-q4_K_M', 'd8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04',
               3324173934, 4205751296, 'qwen35', 89.534, 6.112, [7, 16], [1, 12]),
    _candidate('qwen2.5:7b-instruct-q4_K_M', '845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e',
               4683087332, 7615616512, 'qwen2', 31.181, 9.050, [11, 16], [0, 12]),
]
CANDIDATES[1]['model_info'] = {'general.architecture': 'qwen2', 'qwen2.block_count': 28,
                             'qwen2.attention.head_count_kv': 4, 'qwen2.embedding_length': 3584,
                             'qwen2.attention.head_count': 28}


def _unmeasured(name, digest, size, family):
    model, tag = name.split(':', 1)
    source = f'https://registry.ollama.ai/v2/library/{model}/manifests/{tag}'
    evidence = {'status': 'unknown', 'source': source, 'date': '2026-11-30',
                'device': None, 'input_scope': '仅核对官方清单和配置，未下载权重、未推理或验证筛选质量'}
    return {'name': name, 'digest': digest, 'download_bytes': size, 'quantization': 'Q4_K_M',
            'family': family, 'metadata_source': source, 'metadata_date': '2026-11-30',
            'reason': '提供不同规模的手动选择；仅版本元数据已核对，适配、速度和筛选质量需在目标设备验证',
            'runnable': copy.deepcopy(evidence), 'speed': copy.deepcopy(evidence),
            'quality': {**evidence, 'human_labeled_real_jd_count': 0}}


# Manifest and small config metadata only. File size is not runtime memory.
CANDIDATES.extend([
    _unmeasured('qwen3:0.6b-q4_K_M', '7df6b6e09427a769808717c0a93cadc4ae99ed4eb8bf5ca557c90846becea435', 522653767, 'qwen3'),
    _unmeasured('qwen3:1.7b-q4_K_M', '8f68893c685c3ddff2aa3fffce2aa60a30bb2da65ca488b61fff134a4d1730e7', 1359293444, 'qwen3'),
    _unmeasured('qwen3:4b-instruct-2507-q4_K_M', '0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0', 2497293803, 'qwen3'),
    _unmeasured('qwen3:8b-q4_K_M', '500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41', 5225388164, 'qwen3'),
    _unmeasured('qwen2.5:3b-instruct-q4_K_M', '357c53fb659c5076de1d65ccb0b397446227b71a42be9d1603d46168015c9e4b', 1929912432, 'qwen2'),
    _unmeasured('llama3.2:3b-instruct-q4_K_M', 'a80c4f17acd55265feec403c7aef86be0c25983ab279d83f3bcd3abbcb5b8b72', 2019393189, 'llama'),
])


def candidate(name):
    return copy.deepcopy(next((item for item in CANDIDATES if item['name'] == name), None))


# Exact official Ollama Go templates & parameters for domestic GGUF import
# (fetched from registry.ollama.ai manifests so think/tool/chatml behavior matches).
_QWEN3_THINK_TEMPLATE = """
{{- $lastUserIdx := -1 -}}
{{- range $idx, $msg := .Messages -}}
{{- if eq $msg.Role "user" }}{{ $lastUserIdx = $idx }}{{ end -}}
{{- end }}
{{- if or .System .Tools }}<|im_start|>system
{{ if .System }}
{{ .System }}
{{- end }}
{{- if .Tools }}

# Tools

You may call one or more functions to assist with the user query.

You are provided with function signatures within <tools></tools> XML tags:
<tools>
{{- range .Tools }}
{"type": "function", "function": {{ .Function }}}
{{- end }}
</tools>

For each function call, return a json object with function name and arguments within <tool_call></tool_call> XML tags:
<tool_call>
{"name": <function-name>, "arguments": <args-json-object>}
</tool_call>
{{- end -}}
<|im_end|>
{{ end }}
{{- range $i, $_ := .Messages }}
{{- $last := eq (len (slice $.Messages $i)) 1 -}}
{{- if eq .Role "user" }}<|im_start|>user
{{ .Content }}
{{- if and $.IsThinkSet (eq $i $lastUserIdx) }}
   {{- if $.Think -}}
      {{- " "}}/think
   {{- else -}}
      {{- " "}}/no_think
   {{- end -}}
{{- end }}<|im_end|>
{{ else if eq .Role "assistant" }}<|im_start|>assistant
{{ if (and $.IsThinkSet (and .Thinking (or $last (gt $i $lastUserIdx)))) -}}
<think>{{ .Thinking }}</think>
{{ end -}}
{{ if .Content }}{{ .Content }}
{{- else if .ToolCalls }}<tool_call>
{{ range .ToolCalls }}{"name": "{{ .Function.Name }}", "arguments": {{ .Function.Arguments }}}
{{ end }}</tool_call>
{{- end }}{{ if not $last }}<|im_end|>
{{ end }}
{{- else if eq .Role "tool" }}<|im_start|>user
<tool_response>
{{ .Content }}
</tool_response><|im_end|>
{{ end }}
{{- if and (ne .Role "assistant") $last }}<|im_start|>assistant
{{ if and $.IsThinkSet (not $.Think) -}}
<think>

</think>

{{ end -}}
{{ end }}
{{- end }}"""

_QWEN3_INSTRUCT_TEMPLATE = """{{- $lastUserIdx := -1 -}}
{{- range $idx, $msg := .Messages -}}
{{- if eq $msg.Role "user" }}{{ $lastUserIdx = $idx }}{{ end -}}
{{- end }}
{{- if or .System .Tools }}<|im_start|>system
{{ if .System }}{{ .System }}

{{ end }}
{{- if .Tools }}# Tools

You may call one or more functions to assist with the user query.

You are provided with function signatures within <tools></tools> XML tags:
<tools>
{{- range .Tools }}
{"type": "function", "function": {{ .Function }}}
{{- end }}
</tools>

For each function call, return a json object with function name and arguments within <tool_call></tool_call> XML tags:
<tool_call>
{"name": <function-name>, "arguments": <args-json-object>}
</tool_call>
{{- end -}}
<|im_end|>
{{ end }}
{{- range $i, $_ := .Messages }}
{{- $last := eq (len (slice $.Messages $i)) 1 -}}
{{- if eq .Role "user" }}<|im_start|>user
{{ .Content }}<|im_end|>
{{ else if eq .Role "assistant" }}<|im_start|>assistant
{{ if .Content }}{{ .Content }}{{ end }}
{{- if .ToolCalls }}
{{- range .ToolCalls }}
<tool_call>
{"name": "{{ .Function.Name }}", "arguments": {{ .Function.Arguments }}}
</tool_call>
{{- end }}
{{- end }}{{ if not $last }}<|im_end|>
{{ end }}
{{- else if eq .Role "tool" }}<|im_start|>user
<tool_response>
{{ .Content }}
</tool_response><|im_end|>
{{ end }}
{{- if and (ne .Role "assistant") $last }}<|im_start|>assistant
{{ end }}
{{- end }}"""

_QWEN25_INSTRUCT_TEMPLATE = """{{- if .Messages }}
{{- if or .System .Tools }}<|im_start|>system
{{- if .System }}
{{ .System }}
{{- end }}
{{- if .Tools }}

# Tools

You may call one or more functions to assist with the user query.

You are provided with function signatures within <tools></tools> XML tags:
<tools>
{{- range .Tools }}
{"type": "function", "function": {{ .Function }}}
{{- end }}
</tools>

For each function call, return a json object with function name and arguments within <tool_call></tool_call> XML tags:
<tool_call>
{"name": <function-name>, "arguments": <args-json-object>}
</tool_call>
{{- end }}<|im_end|>
{{ end }}
{{- range $i, $_ := .Messages }}
{{- $last := eq (len (slice $.Messages $i)) 1 -}}
{{- if eq .Role "user" }}<|im_start|>user
{{ .Content }}<|im_end|>
{{ else if eq .Role "assistant" }}<|im_start|>assistant
{{ if .Content }}{{ .Content }}
{{- else if .ToolCalls }}<tool_call>
{{ range .ToolCalls }}{"name": "{{ .Function.Name }}", "arguments": {{ .Function.Arguments }}}
{{ end }}</tool_call>
{{- end }}{{ if not $last }}<|im_end|>
{{ end }}
{{- else if eq .Role "tool" }}<|im_start|>user
<tool_response>
{{ .Content }}
</tool_response><|im_end|>
{{ end }}
{{- if and (ne .Role "assistant") $last }}<|im_start|>assistant
{{ end }}
{{- end }}
{{- else }}
{{- if .System }}<|im_start|>system
{{ .System }}<|im_end|>
{{ end }}{{ if .Prompt }}<|im_start|>user
{{ .Prompt }}<|im_end|>
{{ end }}<|im_start|>assistant
{{ end }}{{ .Response }}{{ if .Response }}<|im_end|>{{ end }}"""

_QWEN3_THINK_PARAMS = {
    'repeat_penalty': 1,
    'stop': ['<|im_start|>', '<|im_end|>'],
    'temperature': 0.6,
    'top_k': 20,
    'top_p': 0.95,
}
_QWEN3_INSTRUCT_PARAMS = {
    'repeat_penalty': 1,
    'stop': ['<|im_start|>', '<|im_end|>'],
    'temperature': 0.7,
    'top_k': 20,
    'top_p': 0.8,
}
_QWEN25_SYSTEM = 'You are Qwen, created by Alibaba Cloud. You are a helpful assistant.'


def _modelscope_mirror(repo, filename, size, sha256, *, template, parameters=None, system=None):
    return {
        'provider': 'ModelScope',
        'label': '魔搭国内源',
        'repo': repo,
        'filename': filename,
        'url': f'https://modelscope.cn/models/{repo}/resolve/master/{filename}',
        'size': size,
        'sha256': sha256,
        'template': template,
        'parameters': copy.deepcopy(parameters) if parameters else {},
        'system': system,
    }


DOMESTIC_MIRRORS = {
    'qwen3:0.6b-q4_K_M': _modelscope_mirror(
        'unsloth/Qwen3-0.6B-GGUF', 'Qwen3-0.6B-Q4_K_M.gguf',
        396705472, 'ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a',
        template=_QWEN3_THINK_TEMPLATE, parameters=_QWEN3_THINK_PARAMS,
    ),
    'qwen3:1.7b-q4_K_M': _modelscope_mirror(
        'unsloth/Qwen3-1.7B-GGUF', 'Qwen3-1.7B-Q4_K_M.gguf',
        1107409472, 'b139949c5bd74937ad8ed8c8cf3d9ffb1e99c866c823204dc42c0d91fa181897',
        template=_QWEN3_THINK_TEMPLATE, parameters=_QWEN3_THINK_PARAMS,
    ),
    'qwen3:4b-instruct-2507-q4_K_M': _modelscope_mirror(
        'unsloth/Qwen3-4B-Instruct-2507-GGUF', 'Qwen3-4B-Instruct-2507-Q4_K_M.gguf',
        2497281120, '3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597',
        template=_QWEN3_INSTRUCT_TEMPLATE, parameters=_QWEN3_INSTRUCT_PARAMS,
    ),
    'qwen3:8b-q4_K_M': _modelscope_mirror(
        'Qwen/Qwen3-8B-GGUF', 'Qwen3-8B-Q4_K_M.gguf',
        5027783488, 'd98cdcbd03e17ce47681435b5150e34c1417f50b5c0019dd560e4882c5745785',
        template=_QWEN3_THINK_TEMPLATE, parameters=_QWEN3_THINK_PARAMS,
    ),
    'qwen2.5:3b-instruct-q4_K_M': _modelscope_mirror(
        'Qwen/Qwen2.5-3B-Instruct-GGUF', 'qwen2.5-3b-instruct-q4_k_m.gguf',
        2104932768, '626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d',
        template=_QWEN25_INSTRUCT_TEMPLATE, system=_QWEN25_SYSTEM,
    ),
    'qwen2.5:7b-instruct-q4_K_M': _modelscope_mirror(
        'bartowski/Qwen2.5-7B-Instruct-GGUF', 'Qwen2.5-7B-Instruct-Q4_K_M.gguf',
        4683074240, '65b8fcd92af6b4fefa935c625d1ac27ea29dcb6ee14589c55a8f115ceaaa1423',
        template=_QWEN25_INSTRUCT_TEMPLATE, system=_QWEN25_SYSTEM,
    ),
    'qwen3.5:4b-q4_K_M': _modelscope_mirror(
        'unsloth/Qwen3.5-4B-GGUF', 'Qwen3.5-4B-Q4_K_M.gguf',
        2740937888, '00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4',
        template=_QWEN3_THINK_TEMPLATE, parameters=_QWEN3_THINK_PARAMS,
    ),
}


def mirror_source(name):
    return copy.deepcopy(DOMESTIC_MIRRORS.get(name))


def quality_recommendations():
    return [copy.deepcopy(item) for item in CANDIDATES if item['quality']['status'] == 'passed']


def estimate_resources(item, num_ctx, concurrency, model_info=None):
    """Planning ranges, not measurement or a guarantee of fit. FP16 KV assumed."""
    if type(concurrency) is not int or not 1 <= concurrency <= 16:
        raise ValueError('估算并发必须为 1～16；不会更改服务实际并发')
    if type(num_ctx) is not int or not 2048 <= num_ctx <= 1048576:
        raise ValueError('上下文预算无效')
    info = model_info or (item or {}).get('model_info', {})
    params = info.get('general.parameter_count') or (item or {}).get('parameters')
    family = info.get('general.architecture') or (item or {}).get('family')
    bits = (item or {}).get('effective_bits')
    weights = [int(params * bit / 8 * factor) for bit, factor in zip(bits, (1.1, 1.4))] if params and bits else None
    kv = None
    # Dense GQA only. Hybrid/recurrent architectures need their own evidence.
    if family in ('qwen2', 'llama'):
        keys = [f'{family}.{suffix}' for suffix in ('block_count', 'attention.head_count_kv',
                                                   'embedding_length', 'attention.head_count')]
        values = [info.get(k) for k in keys]
        if all(type(v) is int and v > 0 for v in values):
            layers, heads_kv, embedding, heads = values
            kv = int(2 * layers * heads_kv * (embedding / heads) * 2 * num_ctx * concurrency)
    # Explicit planning allowance for graph/workspace/runtime buffers; never reported as usage.
    overhead = [int((.5 + .25 * concurrency) * 1024**3), int((1.5 + .5 * concurrency) * 1024**3)]
    total = [weights[i] + kv + overhead[i] for i in range(2)] if weights and kv is not None else None
    return {'kind': 'estimate_not_measurement', 'weights_bytes_range': weights,
            'context_cache_bytes': kv, 'runtime_buffers_bytes_range': overhead, 'total_bytes_range': total,
            'num_ctx': num_ctx, 'concurrency_assumption': concurrency,
            'assumptions': '权重共享；FP16 KV；图与运行缓存为规划余量；不包括其他应用；不保证全部适配 GPU',
            'unknown_reason': None if total else '权重精度或缓存结构未知，不能给出完整运行内存估算'}
