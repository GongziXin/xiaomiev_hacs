# Xiaomi EV 小米汽车 · Home Assistant / HACS

非官方集成，集成域 `xiaomiev`，版本 `0.1.1`。最低要求 **Home Assistant Core 2026.8.3**，使用界面配置，不需要 YAML 或额外的 Python 运行时依赖。可以直连小米云，也可以只读取自部署的 Xiaomi EV Mate。两种方式任选其一，不需要同时安装。

> **验证范围**：已在 Python 3.14 下分别使用 Home Assistant Core 2026.8.3 和 2026.12.3 运行模拟接口测试。未用真实小米账号、车辆或在线 Mate 服务联调。直连使用非公开的 App 接口，可能因车型、账号风控、授权或接口升级而不可用。Mate 也依赖其后端的数据来源，不是车辆本地蓝牙协议。

## 安装

**HACS 自定义仓库**

1. 打开 HACS → 右上角菜单 → 自定义存储库。
2. 输入 `https://github.com/GongziXin/xiaomiev_hacs`，类别选择「集成」，点击「添加」。
3. 搜索并下载 **Xiaomi EV 小米汽车**，然后重启 Home Assistant。

**手动安装**：下载并解压本仓库源码，将 `custom_components/xiaomiev` 整个文件夹复制到 HA 配置目录的 `custom_components/` 下。确认路径为 `/config/custom_components/xiaomiev/manifest.json`，然后重启 Home Assistant。

**从 `micar_base` 迁移**：先备份并停用旧条目，避免两套集成同时轮询。新版不会读取旧集成的凭据，也不覆盖其文件；需重新授权，并将仪表盘和自动化改为新实体。确认新集成满足需求后再删除旧条目。

## 接入方式

打开 **设置 → 设备与服务 → 添加集成 → Xiaomi EV 小米汽车**。

### A. 小米账号直连（无需 Mate）

1. 建议车主在小米汽车 App 内将车辆授权给专用的共享账号。使用该账号登录，设备 ID 留空。使用主账号时填写自己小米汽车 App 对应的设备 ID；若不具备该信息，建议使用共享账号或 Mate。
2. 按提示完成短信验证。如果小米要求图片验证码、人工验证等额外步骤，本版本无法在 HA 内完成。
3. 多辆车时选择一辆；添加其他车请重复添加集成。支持已交付的自有和授权车辆。
4. 默认只读。在条目的「配置」中可分别启用 GPS 和远程空调。空调支持开关、目标温度 16–32 °C（步长 0.5 °C）。只发送一次命令，之后读取状态确认；如果未确认，先在 App 核实，不要连续重试。**不提供解锁、远程启动或后备箱开关等指令**。

### B. 自部署 Xiaomi EV Mate（只读）

1. 在 Mate 中确认车况正常。个人中心 → 基本信息 → 开放 API，创建仅有「车辆信息」权限的 API Key。
2. 在 HA 中输入自己的服务根地址（如 `https://ev.example.com`）及密钥，地址不要带 `/api/openapi/v1`。请优先使用 HTTPS；HTTP 会明文传输密钥，只能在可信隔离网络中使用。请填写最终地址，集成不会自动跟随 Mate 重定向。
3. 只读取 `GET /api/openapi/v1/vehicles` 和 `GET /api/openapi/v1/vehicles/status/{vehicleId}`。不提交小米账号密码，不写入充电费用，不调用 AI。车辆 ID 为 Mate 数据库内部 ID，迁移或重建数据库后请核实绑定。

## 实体

| 数据 | 小米云 | Mate |
|---|:---:|:---:|
| 电量、剩余续航、总里程、车内温度、四轮胎压、车位 | ✓ | ✓ |
| 动态续航、充电中、哨兵模式 | — | ✓ |
| 挡位、四窗开度、车门锁、后备箱、空调状态与设定温度 | ✓ | — |
| GPS 地图追踪、空调控制 | 可选 | — |

- 每辆车一个设备、一个配置条目，共用一次状态轮询。默认间隔 **120 秒**，可配置 60–3600 秒。如果遇到限频，请增加间隔。部分车辆数据可能有延迟，不要将数据当作行车安全判断依据。
- 车门锁为 HA `lock` 类型二进制传感器，`on` 表示**未锁**。后备箱运动中、缺失值及无法识别的状态为未知。直连仅在 P 挡查车位。胎压统一按 bar 提供，直连 PSI 换算及 Mate 字段单位需实车核对。定位只对坐标类型 2 进行 GCJ-02 到 WGS-84 近似转换。
- 直连在认证过期时自动尝试续期，读取请求至多重试一次；授权被拒绝时按 HA 提示重新认证，保留实体 ID。Mate 更换密钥时使用原服务地址。网络异常或空数据不会被视作电量为零。
- **隐私**：直连配置保存小米续期凭据、账号标识、设备 ID 和车辆标识，不保存密码、短信验证码；Mate 配置保存服务地址和 API Key。保护 HA 的 `.storage` 和备份。位置、车位等可能被 HA 历史记录保存；关闭定位不会清除已有历史。反馈问题不要提供密码、令牌、Cookie、车架号或精确位置。

## 参考与兼容性

- [chhc007/micar_homeassistant](https://github.com/chhc007/micar_homeassistant)（`5548b9a`，MIT）：参考小米登录、车辆 API、IID、胎压与坐标处理。旧版在测试环境中可导入，但使用已弃用的空调温度属性；免短信路径丢弃登录结果，续期时把响应头转成普通字典可能丢失多个 Cookie。此处重新实现异步登录、独立 Cookie 会话和重定向处理。没有原始故障日志，不能断言上述问题就是旧版失效的唯一原因。
- [Ponyix/xiaomiev-mate](https://github.com/Ponyix/xiaomiev-mate)（`bfee536`）：公开仓库为部署文件和说明，适配其 [Open API v1](https://www.xiaomievmate.com/issues/open-api)，不是复制后端。
- [killic41/dji-power-local](https://github.com/killic41/dji-power-local)（`5ae99a4`）：借鉴多数据源配置、按能力创建实体、重新认证及写后回读。没有复用 DJI 蓝牙协议。
- HA 侧采用 `ConfigEntry.runtime_data`、`DataUpdateCoordinator`、`OptionsFlowWithReload`。根据 HA 提供的接口选择表单库（`voluptuous` 或 `probatio`）、空调温度属性和配置条目加载/卸载方式。升级无需重新添加车辆。

## 开发和发布

使用 Python 3.14.2 或以上的 3.14 环境。以下以最低支持版本为例；回归测试时在另一个虚拟环境中将安装命令里的 `2026.8.3` 换成 `2026.12.3`：

```sh
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-test.txt homeassistant==2026.8.3
python -m pytest -q
ruff check .
ruff format --check .
```

测试使用模拟网络响应和临时 HA 实例，不需要账号。如需报告问题，请在 [Issues](https://github.com/GongziXin/xiaomiev_hacs/issues) 中注明 HA 版本、集成版本和接入方式，并先对日志脱敏。

许可证：MIT，详见 [LICENSE](LICENSE) 和 [集成许可声明](custom_components/xiaomiev/LICENSE)。
