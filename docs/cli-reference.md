# 命令行参考

采集选项必须位于脚本路径或 `-m` 之前。其后的参数原样交给被观察程序。使用 `-o` 将报告和应用的标准输出分开。

```bash
python -m callwatch --help
python -m callwatch -f oneline demo/deco.py
python -m callwatch -f json -o module.json --allowed-dirs="$PWD/demo_pkg" -m demo_pkg.app
python -m callwatch --filter=python -f json -o paths.json --allowed-dirs="$PWD/demo:$PWD/examples" demo/app.py
```

## 事件开关

| 选项 | 在基础栈上增加的内容 |
| --- | --- |
| `--flow` | 进入或恢复顺序、同线程已记录的父事件 ID |
| `--duration` | 主机开始与结束时间、总耗时、自身耗时（ns） |
| `--metadata` | 参数与返回类型、容器长度（项）、可用的调用行号和任务 ID |

三项可独立使用。默认范围与标记规则见[使用指南](user-guide.md)。只有启用计时才支持 `python -m callwatch.trace`。

自动范围下，脚本编译和 `-m` 入口解析在事件采集之前完成。入口模块本身会产生执行段。显式 `--all` 保留原版启动路径。设置环境变量 `CALLWATCH_PROFILE=1` 可强制扩展模式使用 profile 回退。

## 通用选项

| 选项 | 作用 |
| --- | --- |
| `--allowed-dirs DIRS` | `:` 分隔的绝对目录。只记录定义在这些目录下的调用 |
| `--all` | 记录每一次调用，包括标准库和第三方库。不能与 `--allowed-dirs` 同用 |
| `-f, --format text\|oneline\|json` | 输出格式，基础栈默认 `text`，启用扩展默认 `json` |
| `-o, --output FILE` | 把 callwatch 的输出写到 FILE。默认为空，写到 stdout |
| `-s, --source` | 每个帧下面附一行源码 |
| `--no-dedupe` | 每次命中都单独记录一条栈。扩展事件始终逐次记录 |
| `--max-hits N` | 基础栈与事件各有 N 条额度。0 表示不限。C 过滤器按内部栈键计数 |
| `--max-user-code-stack-length N` | user-code 帧数超过 N 时整条不记录，-1 表示不限，基础栈默认 32 帧。显式设置时也限制已记录事件的嵌套深度 |
| `--keep-bootstrap` | 保留 runpy、importlib 的帧 |
| `--filter auto\|python\|c_portable\|c_native` | 选择过滤器，默认 `auto` |
| `-m, --module MODULE` | 按模块运行，等价于 `python -m MODULE` |
| `-q, --quiet` | 不打印横幅和汇总 |
| `--strict` | 扩展模式检查事件，基础模式检查栈。无命中时以状态码 3 退出 |
| `-h, --help` | 帮助 |
| `-V, --version` | 版本 |

## 退出码

脚本正常结束时为 0。脚本自己的 `sys.exit(n)` 原样传递。未捕获的异常打印脚本自己的 traceback 后以 1 退出。用法错误为 2。`--strict` 无命中为 3。Ctrl-C 为 130。

## 目录与深度

默认范围是 **user-code**（用户代码）。记录代码对象所在文件不在标准库、`site-packages` / `dist-packages` 或 callwatch 自身目录的调用。排除路径在启动时从 `sysconfig` 和 `site` 自动算出，用户不需要提供目录。装在 `site-packages` 里的自有包默认不算 user-code。用 `--allowed-dirs` 指过去或 `--all` 即可。

`--allowed-dirs` 换成显式的目录范围，只记录代码对象定义在这些目录下的调用。值是一组绝对路径，用 `:` 分隔。

```bash
python -m callwatch --allowed-dirs="$PWD/demo:$PWD/examples" demo/app.py
```

匹配依据为被调用函数定义文件的绝对路径。目录边界按路径分隔符判断，因此`/repo/a` 匹配 `/repo/a/x.py`，不匹配 `/repo/ab/x.py`。路径会做 `realpath`，尾部斜杠和符号链接都会被解析。可以重复给 `--allowed-dirs`，取并集。每一项都必须是绝对路径。

不存在或拼错的目录不会单独报错，只是里面的函数不会命中。需要“必须有命中”时用 `--strict`。

`--max-user-code-stack-length 32` 是基础栈的默认配置。这个上限只数 user-code 帧，非 user-code 帧不计入。超过时整条不记录。要保留深栈就把它调大，`-1` 表示不限。

`--all` 关闭范围过滤，记录每一次调用，包括标准库和第三方库。它不能和 `--allowed-dirs` 同用。没有 glob、`@FILE`、逗号分隔这些写法，也没有排除项。

[返回文档目录](index.md)
