# Installing HOA for OpenCode

Install all general HOA skills globally for OpenCode with [`npx skills`](https://github.com/vercel-labs/skills):

```sh
npx skills add wxxb789/hoa -g -a opencode -s '*' -y
```

Install one skill or a sibling closure by name (`npx skills add wxxb789/hoa -g -a opencode -s <name>`).

## Optional DeepSeek V4.1 Flash extension

Only if you run **DeepSeek V4.1 Flash** sessions in OpenCode, enable the model-gated
[`extensions/dsv41f-enhance`](../extensions/dsv41f-enhance/README.md) adapter
(`adapters/opencode.ts`). Non-DSv4.1F models incur zero prompt tokens and zero overhead.
