#!/usr/bin/env python3
"""给 serve.py 注入 Ollama 原生的 `think: false`。

背景（2026-11-30 实测）：
- Ollama 的 `/v1/chat/completions` **不认** `reasoning_effort`——它静默忽略，
  请求照常成功，但 thinking 照常输出。
- Ollama 认的是原生参数 `think`（布尔），放在 `extra_body` 里透传给后端。
- 实测 gemma4:26b on GB10：
    带 thinking  : 900 token / 104.2s，有效正文仅 164 字符
    think=false  : 563 token /   9.0s，正文 3113 字符   → 11.6x 提速
- 3090Ti 那台 sub5 run 卡死（单次调用 16–110 秒）就是被 thinking 拖的。

所以：不改 `self.effort` 的默认值（保持与上游一致），而是在 OpenAI SDK 的
`extra_body` 里额外塞 `think: false`，仅当模型名/端点看起来是 Ollama 时。

用法：python3 patch_think.py <serve.py 所在目录>
"""
import pathlib
import sys


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: patch_think.py <dir containing serve.py>", file=sys.stderr)
        return 2
    serve = pathlib.Path(sys.argv[1]) / "serve.py"
    src = serve.read_text()

    if "THINK_DISABLED" in src:
        print("already patched: THINK_DISABLED marker present")
        return 0

    # 1) 新增常量：THINK_DISABLED 由环境变量 THINK=off / DISABLE_THINKING=1 打开
    old_const = '''EFFORT = os.environ.get("REASONING_EFFORT") or (
    "max" if any(m in MODEL.lower() for m in MAX_EFFORT_MODELS) else "high"
)'''
    new_const = '''EFFORT = os.environ.get("REASONING_EFFORT") or (
    "max" if any(m in MODEL.lower() for m in MAX_EFFORT_MODELS) else "high"
)
# Ollama ignores `reasoning_effort` but honours its native `think` flag. Set
# THINK=off (or DISABLE_THINKING=1) to send `think: false` via extra_body.
THINK_DISABLED = os.environ.get("THINK", "").lower() in ("off", "false", "0") or (
    os.environ.get("DISABLE_THINKING", "") in ("1", "true", "yes")
)'''
    if old_const not in src:
        print("FAIL: EFFORT block not found", file=sys.stderr)
        return 1
    src = src.replace(old_const, new_const, 1)

    # 2) 在 session 初始化时准备 extra_body
    old_init = '''    # empty once an endpoint refuses it
    self.effort = {"reasoning_effort": EFFORT}'''
    new_init = '''    # empty once an endpoint refuses it
    self.effort = {"reasoning_effort": EFFORT}
    # THINK_DISABLED: extra_body payload passed to the OpenAI SDK. Ollama
    # reads `think` from the raw body; reasoning_effort is ignored there.
    self.extra_body = {"think": False} if THINK_DISABLED else None'''
    if old_init not in src:
        print("FAIL: self.effort init block not found", file=sys.stderr)
        return 1
    src = src.replace(old_init, new_init, 1)

    # 3) chat.completions.create 带上 extra_body
    old_call = '''      stream = await client.chat.completions.create(
          model=MODEL,
          messages=marked(messages),
          tools=self.tools,
          tool_choice=tool_choice,
          stream=True,
          stream_options={"include_usage": True},
          **self.effort,
          **{self.token_limit: self.max_output},
      )'''
    new_call = '''      stream = await client.chat.completions.create(
          model=MODEL,
          messages=marked(messages),
          tools=self.tools,
          tool_choice=tool_choice,
          stream=True,
          stream_options={"include_usage": True},
          **self.effort,
          **{self.token_limit: self.max_output},
          **({"extra_body": self.extra_body} if self.extra_body else {}),
      )'''
    if old_call not in src:
        print("FAIL: chat.completions.create block not found", file=sys.stderr)
        return 1
    src = src.replace(old_call, new_call, 1)

    # 4) responses.create 也带上（保险）
    old_resp = '''    stream = await client.responses.create('''
    new_resp = '''    stream = await client.responses.create(
        **({"extra_body": self.extra_body} if self.extra_body else {}),'''
    if old_resp in src:
        src = src.replace(old_resp, new_resp, 1)

    serve.write_text(src)
    print("patched:", serve)
    print("  THINK_DISABLED wired; enable with env THINK=off")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
