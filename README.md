<div align="center">

<img src="docs/images/logo.png" width="120" alt="PB_ElainaBot">

# PB_ElainaBot

</div>

ElainaBot_v2 插件：把 PB 框架（[mirai-compiler-framework](https://github.com/tiedanGH/mirai-compiler-framework)，运行在 Mirai Console 上）经 [Overflow](https://github.com/MrXiaoM/Overflow)（OneBot v11）桥接到 QQ 官方机器人。

```
QQ 开放平台 ⇄ ElainaBot_v2 ⇄ 本插件（OneBot v11 正向 WebSocket 端点）⇄ Overflow ⇄ Mirai Console + PB
```

- **入站**：只把「`/` + PB 指令名」转给 PB，开头的 `/` 换成 PB 端的指令前缀（默认 `#`）。触发者必须已绑定 QQ 号，群必须在白名单里、已绑定群号、是全量群并授权了主动消息；不满足时回固定提示，未绑定的用户还会看到绑定按钮。
- **出站**：PB 发出的每一条消息先做格式转换（指令提示改回 `/`、PB 文字里的 @ 标记换成全角、@ 段转成官方 @、图片转 Markdown），再经中央 LLM 审核文字与图片，通过后才上传图床并发送；审核失败、超时或不可用一律拦截。PB 的硬编码回复整条匹配模板白名单（随仓库提供，`mod/audit/whitelist_templates.json`）时，只把其中的项目名、用户输入与异常信息送审；数字、QQ 号、时间等免审部分必须通过格式校验，否则照常送审。
- **转发消息**：PB 的合并转发（含超长输出）排成长图，放进同一条 Markdown 发送，末尾注明由转发消息转换。只有一条时排成一张长图，有多条时分成几张；排版前的全部文字与每一张原图审核通过后，才绘制并上传。单张高度与张数上限可以在配置页调整（默认单条 12000 像素、多条 8000 像素，最多 6 张），放不下的内容不显示，并在末尾注明。
- **引用**：PB 用引用回复的消息（各指令的回复）转成官方的引用，引用触发指令的那条消息；本插件自己的提示也引用触发它的消息。项目的运行结果按 PB 的做法 @ 触发者，不带引用；转发消息的引用会被 Overflow 丢掉。平台拒绝引用时去掉引用重发。
- **被动消息池**：每条收到的消息都登记被动凭证，发送时优先被动回复，池里没有可用凭证再推主动消息。发送失败由本插件处理（换凭证、重发或记进出站记录），框架不会再往同一会话发 `api_error` 模板。

## 部署

### 1. ElainaBot 侧

1. 把仓库放到 `plugins/PB_ElainaBot`（推荐 `git clone`；用压缩包部署的，可以在面板「更新」页「初始化为 git 仓库」）。插件依赖 Pillow，框架加载插件前会按根目录的 `requirements.txt` 自动安装。
2. 安装中文字体，转发消息排成长图时要用：Debian / Ubuntu 执行 `apt install fonts-noto-cjk fonts-noto-color-emoji`（后者用来显示彩色表情），Windows 自带的字体可以直接使用。没有中文字体时转发消息只回固定提示，装好后立即生效；面板「概览」页显示正在使用的字体，已经找到字体后再补装的，重新加载插件才会用上。
3. 在「插件管理 → 机器人绑定」里把本插件**只绑定到 PB 专用的官方机器人**。本插件没有绑定机器人时不处理任何消息。
4. **其他插件必须各自绑定到自己的机器人。** 框架的绑定只在插件一侧生效：没有绑定机器人的插件会收到所有机器人的消息，包括 PB 机器人的消息；它们的回复不经过本插件的审核。
5. PB 机器人的配置里要有 `robot_qq`（Overflow 把它当作 bot 账号，没有时拒绝连接）与 `owner_ids`（`/绑定群` 仅主人可用）。
6. 审核口径随仓库提供，在 `mod/audit/audit_prompt.md`（各违规分类的定义与判定标准，分类 ID 与 `mod/prompts.py` 一致）。要按本地情况调整，可以在 `plugins/PB_ElainaBot/data/audit_prompt.md` 放一份覆盖（不入库，存在且非空时优先使用）。**两份都缺失或为空时，PB 的输出全部拦截。**
7. 在面板「PB 框架桥接 → 配置」里选择审核服务商与模型（**模型必须支持读图**），把要开放的群加入白名单。

### 2. Overflow 与 Mirai Console 侧

1. Overflow 配置（`config/top.mrxiaom.overflow/config.json`）的 `connections` 里加一条正向 WebSocket 连接。面板「配置」页底部会给出可直接粘贴的 JSON：

   ```json
   {"enable": true, "type": "websocket", "host": "ws://127.0.0.1:18095/onebot/<appid>", "token": "<面板里的 token>", "no_platform": true}
   ```

   `host` 后面不要再加查询参数（Overflow 会自己追加 `?access_token=`）。
2. **先启动 ElainaBot，再启动 Mirai Console。** Overflow 首次连接失败、或启动序列出错时会直接关闭 Mirai Console；不想这样可以给 JVM 加 `-Doverflow.not-exit=true`。之后断线由 Overflow 自动重连。
3. Mirai Console 的指令前缀 `commandPrefix` 必须与本插件配置的「PB 端指令前缀」一致（默认 `#`），并在 Mirai Console 里给用户授予 PB 指令权限。
4. PB 的快捷前缀不能是 `#`，也不能是 `#` 加字母或汉字（默认的 `##` 不冲突）；`enable_censor` 保持关闭。PB 的长输出会转成合并转发，由本插件排成长图发送。
5. Overflow 装了 [LocalFileService](https://github.com/MrXiaoM/LocalFileService) 时，图片以 `file:///` 本地路径传给本插件（PB 与 ElainaBot 同机，直接读文件）：
   - 本插件只读允许的目录：LocalFileService 的默认临时目录（`data/top.mrxiaom.overflow-local-file-service`）、PB 的 `cache/` 与 `images/` 目录自动允许；改过 LocalFileService `tempFolder` 的，在配置页「本地图片目录」里加上它的绝对路径。
   - **把 LocalFileService 配置（`config/top.mrxiaom.overflow-local-file-service/config.yml`）里的 `useFileIfAvailable` 设为 `false`**，然后执行 `/lfs reload`。PB 从 v2.0.0 起把 Markdown、LaTeX 渲染图和下载的图片存成每次不同名的临时文件，上传后立即删除；LocalFileService 默认直接引用原文件路径（黑名单默认只有 `temp`），轮到本插件读取时文件已经不在了。设为 `false` 后，它在 PB 上传图片时就把内容复制到自己的临时目录（按 `cleanDate` 保留，默认 7 天），不受 PB 删除原文件的影响。只想让 PB 的图片走复制的，也可以保留默认值，改为给 `useFileBlacklist` 加上 `site.tiedan.mirai-compiler-framework`。
   - 图片读取失败时，原因会写进日志与面板「出站记录」的备注。

### 3. 绑定与上线

- 群号：主人在群里发送 `/绑定群 <群号>`，或在面板「绑定」页编辑。
- 用户：在任意群或私聊里发送 `/绑定 <QQ 号>`，核对通过后自动绑定，回复下方带「个人信息」按钮（填入 `/pb profile`）；也可以由管理员在面板「绑定」页核实身份后绑定，「最近触发的未绑定用户」里可以一键填入。更换 QQ 号只能由管理员在面板操作。
- 自助绑定的核对（配置项 `self_bind`，默认开启）：
  - 核对用的是第三方接口 `xiaodi.ykxbl.top`，请求里有 appid、该用户的 openid 与所填 QQ 号。不想把这些信息交给第三方时，在配置页关闭自助绑定，改为全部人工绑定。
  - 接口判断的依据是两边的头像是否一致，**换上别人的头像就能通过**，而 PB 按 QQ 号认管理员、存数据。请把全部 PB 管理员的 QQ 号填进配置项「禁止自助绑定的 QQ 号」（`protected_qq`，默认为空），这些号只能在面板绑定；机器人自己的 QQ 号始终不能自助绑定。
  - 使用默认头像的 QQ 号与不存在的 QQ 号无法判断，不予绑定。每人每天最多 5 次验证不通过；接口不可用时不绑定，也不计次数。
  - 面板「绑定」页的「来源」一栏会标出哪些是自助绑定。
- 新装时默认开启**预演模式**：照常转换与审核，但不向官方发送任何消息，结果在「出站记录」里查看。确认审核结果无误后，再在配置页关闭预演。

## 指令

| 指令 | 说明 |
|---|---|
| `/pb` `/run` `/bk` `/img` `/glot` `/f` 等 PB 指令（含中文别名） | 转给 PB；英文指令名不区分大小写 |
| `/绑定 <QQ 号>` | 核对通过后把自己绑定到该 QQ 号；已绑定的用户不能自行更换 |
| `/绑定群 <群号>` | 仅主人：把当前群绑定到群号 |

快捷前缀（`##项目`）与以 `run` 开头的普通消息（自定义运行）不转发；`##项目` 可以用 `/run 项目` 代替。

## 面板

概览（连接、审核状态、被动消息池）、绑定、出站记录、拦截留档（可搜索筛选，含图片）、统计、配置、更新（按 commit 检查与拉取）。

## 暂不支持

语音、视频、动图、撤回，均回固定提示或返回失败。

转发消息排成长图时，动图只显示第一帧，语音与视频换成文字说明；Overflow 会丢掉转发消息里再套的转发，这部分内容到不了本插件，图上只能注明。

## 开发

- 测试：在能 import 框架 `core` 包的 Python 3.11+ 环境里运行（装好框架依赖、插件根目录的 `requirements.txt` 与 `tests/requirements-test.txt`）：

  ```bash
  FRAMEWORK_ROOT=<ElainaBot_v2 根目录> python -m pytest tests
  ```

  测试只用临时沙箱与本地裸仓库，不连接官方接口与外部网络。
- 模板白名单：PB 的回复文案变化后重新提取草稿、生成审阅重点（需要本地的敏感字样表），审阅后转成运行时清单。草稿、审阅重点与字样表放在 `data/`，不入库；`mod/audit/whitelist_templates.json` 入库，插件发现它变化后自动重新载入。

  ```bash
  python -I tools/extract_pb_templates.py <PB 仓库>/src/main/kotlin/site/tiedan data/whitelist_draft.md data/whitelist_draft.json
  python -I tools/review_whitelist.py data/whitelist_draft.json data/review_words.txt data/whitelist_review.md
  python -I tools/build_whitelist.py data/whitelist_draft.json
  ```
- 同步到本地测试环境（只同步已提交的文件，有未提交改动时拒绝运行）：

  ```bash
  bash tools/sync_to_test.sh <测试环境框架的 plugins 目录>
  ```
