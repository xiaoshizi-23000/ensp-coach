# 园区网综合实验

按题图构建 18 台设备、16 条有线链路，覆盖 VLAN、RSTP、三层交换、单臂路由、RIPv2、DHCP、CAPWAP、WLAN 隧道转发和 Easy-IP。

## 直接运行已配置工程

本机已用 eNSP 打开解压后的副本，冷启动后通过 **75/75 项设备检查**。6 台终端共测了 **17 条路径**，每条路径最后一次测试均收到 5 个回包。可在本次交付的 `verification/cold-start/` 目录查看拓扑截图 `topology.png`、检查记录 `checks.json` 和终端统计 `endpoints.json`。

1. 将 `campus-comprehensive-configured.zip` **完整解压到一个目录**。在 eNSP 中打开其中的 `campus-comprehensive.topo`。本机已解压的副本位于 `workspace/campus-comprehensive/configured/`。
2. 保留 `.topo` 旁以设备 ID 命名的目录。3 台 AR 和 AC 读取各自的 `vrpcfg.zip`，5 台交换机读取 `flash.efz`，Server1 读取 `PC.xml`。Fit AP 通过 AC 接收业务配置。
3. 若已有此实验运行，直接使用当前窗口。重新打开时点击 eNSP 工具栏的“启动所有设备”，等待 AC 上的 `display ap all` 显示 AP1 属于 `aps` 且状态为 `nor`。`display vap all` 应有两行 `mywifi`，状态均为 `ON`。
4. **冷启动后需要重新关联无线终端。** 双击 STA1 和 Cellphone1，在“Vap 列表”保留 DHCP，点击“更新”，选择 `mywifi` 再点击“连接”。要复现双频测试，STA1 选 2.4 GHz，手机选 5 GHz。本次对应信道 1 和 149，实际信道可能变化。
5. 在 AC 执行 `display station all` 和 `display ip pool interface Vlanif40 used`。确认两台终端都得到 `192.168.40.x` 地址后，按下方验收表发包。

本次用到的 10 个 console 依次为 R1、AR1、R2、SW1 至 SW5、AC1、AP1，对应 2000 至 2009。两份工程同时启动会占用相同端口。

## 陪练与空白练习

在项目根目录运行 `python app.py`，打开 [园区网综合实验](http://127.0.0.1:7317/?lab=campus-comprehensive)。如果当前环境已显示 10 个在线控制台，直接选择步骤并点击“检查”。想从头配置时，点击“一键搭建”生成新的练习工程，在 eNSP 启动设备后按 12 个步骤操作。第 10 步在 eNSP 中完成终端关联，第 12 步还要从各终端实际发包。

### 用拓扑工作台复核转发路径

1. 在第 3 步完成 RSTP 配置后，打开「监测」并点「采集全图」。选中 SW1 与 SW2 的互联线，点「读取两端」，核对 SW2 的 GE0/0/1 是否为 `ALTE/DISCARDING`。需要对照设备回显时，点「双屏对照」并在两端执行 `display stp brief`。
2. 在「查路径」中依次选 PC1 和 PC3，再打开「避开已测异常」。当上述端口处于阻塞状态且读数有效时，路径应经过 SW1、SW3、SW2。采样结果保留 60 秒，未采集的链路仍可入选。
3. 从 PC1 向 PC3 的 `192.168.10.20` 发包，验证 VLAN10 的实际通信。无线终端先在 AC1 上用 `display station all` 核实关联，再从 AP1 查看有线路径。

在已建立控制台映射的陪练环境中，可从项目根目录执行全套检查。脚本向设备发送查询与 ping，把结果写入 `workspace/campus-comprehensive/last-checks.json`，保留学员原有进度和成绩。

```powershell
python scripts/verify_campus_lab.py
```

## 导出与文件清单

下列第一条命令生成练习版和陪练包。第二条还会读取 eNSP 保存的原生工程，校验设备、接口、端口和对应的启动文件，再导出已配置版。若要打包自己修改过的工程，先在设备上执行 `save`，再在 eNSP 保存拓扑，并把 `--saved-topo` 指向该文件。

```powershell
python scripts/export_campus_lab.py
python scripts/export_campus_lab.py --saved-topo workspace/campus-comprehensive/configured/campus-comprehensive.topo
```

输出目录为 `workspace/campus-comprehensive/`。如果该目录中保留了本次实测记录，可以追加 `--include-verification`，将记录和截图一起打包进两个 eNSP 压缩包。

| 文件 | 用途 |
| --- | --- |
| `campus-comprehensive-configured.zip` | 已配置的原生 eNSP 工程。完整解压后运行，保留设备目录 |
| `campus-comprehensive-ensp.zip` | 练习版拓扑、逐台配置文本、说明和端口清单 |
| `campus-comprehensive.topo` | 练习版单文件，已包含接线和有线终端地址。网络设备从空白配置开始 |
| `configs/` | 9 份配置文本。AC 的命令按视图分段输入，遇到 AP 组切换提示时确认 |
| `campus-comprehensive.zip` | 可导入陪练的实验定义，包含 12 步和 75 项检查 |
| `lab.json`、`manifest.json` | 实验定义、步骤统计和端口清单。已配置包中的清单记录实际启动文件路径 |
| `verification/` | 本次交付的首轮记录、冷启动记录和原始终端输出。重新导出工程时保留原始记录 |

## 题目约定

题干中 AR1 的 DHCP 预留地址写为 `192.168.1.254/24`，与图中 VLAN40 的 `192.168.40.254/24` 冲突。本实验按拓扑采用 **192.168.40.254/24**，并从 DHCP 地址池中排除该地址。AC 的 VLANIF40 是 **192.168.40.1/24**，既是无线用户网关，也是题目指定的主 DNS 地址。

AP 选用本机 eNSP 示例中可确认的 AP6050，AC 为 AC6005，AP 工作于 Fit 模式。固定 AP MAC 为 `00-E0-FC-40-00-01`，序列号为 `21023544831000400001`。STA1 和 Cellphone1 的 MAC 分别为 `54-89-98-40-00-11`、`54-89-98-40-00-12`。

`8.8.8.8` 按要求作为备用 DNS 下发。外网由 R2、Server1 和 PC5 模拟。实测范围包括 DHCP 的 DNS 选项和两个模拟外网网段的 IP 连通性，未配置 DNS 解析服务或真实互联网出口。

## 地址表

| 设备或网段 | 地址 | 网关或对端 |
| --- | --- | --- |
| VLAN10 / SW3 VLANIF10 | 192.168.10.1/24 | PC1、PC3 的网关 |
| PC1 / PC3 | 192.168.10.10/24、192.168.10.20/24 | 192.168.10.1 |
| VLAN20 / SW3 VLANIF20 | 192.168.20.1/24 | PC2 的网关 |
| PC2 | 192.168.20.10/24 | 192.168.20.1 |
| VLAN101 / SW3 VLANIF101 | 172.16.1.1/30 | R1 GE0/0/0 使用 172.16.1.2/30 |
| R1 GE0/0/1 | 172.16.1.5/30 | AR1 GE0/0/1 使用 172.16.1.6/30 |
| R1 GE0/0/2 | 192.168.30.1/24 | PC4 使用 192.168.30.10/24 |
| AR1 GE0/0/0 | 1.1.1.1/30 | R2 GE0/0/0 使用 1.1.1.2/30 |
| VLAN40 / AC1 VLANIF40 | 192.168.40.1/24 | 缺省下一跳 192.168.40.254 |
| AR1 GE0/0/2 | 192.168.40.254/24 | 与 AC 同 VLAN40 |
| AP1、STA1、Cellphone1 | 由 DHCP 分配 192.168.40.0/24 内的地址 | 网关 192.168.40.1 |
| R2 GE0/0/1.100 | 2.2.2.1/24 | VLAN100 / Server1 网关 |
| Server1 | 2.2.2.6/24 | 2.2.2.1 |
| R2 GE0/0/1.200 | 3.3.3.1/24 | VLAN200 / PC5 网关 |
| PC5 | 3.3.3.5/24 | 3.3.3.1 |

## 接线表

| 设备和接口 | 对端设备和接口 |
| --- | --- |
| PC4 Ethernet0/0/1 | R1 GE0/0/2 |
| R1 GE0/0/1 | AR1 GE0/0/1 |
| R1 GE0/0/0 | SW3 GE0/0/2 |
| AR1 GE0/0/0 | R2 GE0/0/0 |
| AR1 GE0/0/2 | SW4 GE0/0/3 |
| SW3 GE0/0/3 | SW1 GE0/0/2 |
| SW3 GE0/0/1 | SW2 GE0/0/2 |
| SW1 GE0/0/1 | SW2 GE0/0/1 |
| SW1 GE0/0/4 | PC1 Ethernet0/0/1 |
| SW1 GE0/0/9 | PC2 Ethernet0/0/1 |
| SW2 GE0/0/4 | PC3 Ethernet0/0/1 |
| SW4 GE0/0/2 | AP1 GE0/0/0 |
| SW4 GE0/0/1 | AC1 GE0/0/1 |
| R2 GE0/0/1 | SW5 GE0/0/24 |
| SW5 GE0/0/1 | Server1 Ethernet0/0/0 |
| SW5 GE0/0/3 | PC5 Ethernet0/0/1 |

STA1 和 Cellphone1 通过无线关联 AP。PC 的端口在 eNSP 界面显示为 `Ethernet0/0/1`，在拓扑文件中对应索引 0。

## 配置顺序与关键结果

1. 给三台路由器、五台交换机和 AC **设置设备名**，核对有线终端地址。
2. 在 SW1、SW2 的 GE0/0/3–8 配置 **VLAN10**，在 SW1 的 GE0/0/9–12 配置 **VLAN20**。交换机三角互联口设为 Trunk，放行 VLAN10/20。SW3 上联 R1 的 GE0/0/2 为 VLAN101 Access。
3. 在 SW3、SW1、SW2 启用 **RSTP**，优先级依次为 0、4096、8192。SW3 的互联口为指定口 `DESI/FORWARDING`，SW2 朝 SW1 的 GE0/0/1 为备用口 `ALTE/DISCARDING`。
4. 按地址表为 SW3 的三个 VLANIF 和三台路由器的物理接口配置 **IP 地址**，先验证相邻设备。
5. 在 SW5 将 GE0/0/1 划入 VLAN100，GE0/0/2–5 划入 VLAN200，GE0/0/24 设为 Trunk。在 R2 子接口用 `dot1q termination vid` 和 `arp broadcast enable` 完成**单臂路由**。
6. 将 SW4 GE0/0/1–3 和 AC GE0/0/1 设为 VLAN40 Access。在 AC 开启 **DHCP**，VLANIF40 使用接口地址池。排除 AR1 `.254`，接口自身 `.1` 自动保留，DNS 为 `.1` 和 `8.8.8.8`，租期五天。CAPWAP 源接口为 VLANIF40，AC 缺省下一跳为 `.254`。
7. 在 SW3、R1、AR1 运行 **RIPv2** 并关闭自动汇总。AR1 的缺省下一跳为 `1.1.1.2`，通过 `default-route originate` 发布。R2 仅保留直连路由，便于验证 NAT 回程。
8. 在 AC 创建名为 `wlan` 的域管理、安全、SSID 和 VAP 模板。国家码设为 `CN`，AP 组为 `aps`，SSID 为 **`mywifi`**，业务 VLAN40，转发方式为 `forward-mode tunnel`。AP 认证使用 `no-auth`，终端开放接入使用 `security open`。两个射频均绑定 VAP。
9. 将 AP 0 绑定至 MAC `00e0-fc40-0001`，命名为 **AP1**，加入 `aps`，等待状态 `nor`。若配置 AP 组时弹出重启确认，输入 `y` 后继续。
10. 在 eNSP 中将**两台无线终端**关联至 `mywifi` 并选择 DHCP。AC 的 `display station all` 应显示两台指定 MAC，`display ip pool interface Vlanif40 used` 应显示相应租约。
11. 用 ACL2000 放行实验内网地址，在 AR1 外网口 GE0/0/0 配置 `nat outbound 2000`。从内侧 R1 发包，确认 **Easy-IP** 将源地址转换为 `1.1.1.1`。
12. 按下表验证终端通信，然后在路由器、交换机和 AC 执行 **`save`** 并确认。S5700 首次询问文件名时按回车接受 `vrpcfg.zip`。最后在 eNSP 中保存拓扑。

## 验收表

| 测试 | 预期 |
| --- | --- |
| PC1 ping 192.168.10.20 | 同 VLAN 跨交换机通信成功 |
| PC1 ping 192.168.20.10 | SW3 跨 VLAN 路由成功 |
| PC1 ping 192.168.30.10 | RIP 园区互通成功 |
| PC1–PC4 分别 ping 2.2.2.6、3.3.3.5 | 有线内网经 Easy-IP 访问两个模拟外网网段 |
| STA1、Cellphone1 核对 DHCP | /24、网关和主 DNS `.1`、备用 DNS `8.8.8.8`，无 `.1`/`.254` 地址冲突 |
| STA1、Cellphone1 分别 ping 有线 PC | 无线隧道和园区回程路由成功 |
| STA1、Cellphone1 分别 ping 2.2.2.6、3.3.3.5 | 无线用户经 AC、AR1 访问模拟外网 |
| SW3 `display stp brief` | 根桥的交换机互联口为指定口 |
| SW3 `display ip routing-table protocol rip` | 学到 VLAN30、VLAN40 和缺省 |
| AC `display ap all`、`display vap all` | AP1 为 nor、SSID mywifi 对应 VAP 为 on |
| AC `display station all` | 两台指定无线终端均在线 |
| AR1 `display nat session all` | 内网源地址被转换为 1.1.1.1 |

ICMP NAT 会话保持时间较短，建议在内侧设备发包后立即查看。AR1 输出完整会话表可能需要十几秒，陪练对两次查询均设置了 90 秒超时。首次 ping 出现超时，可以等链路和路由收敛后复测，并核对最终统计。

## 本机实测记录

2026 年 12 月 14 日，原工程通过 73 项检查。保存工程、关闭 eNSP、解压已配置版并重新启动后，9 台受管设备均载入启动配置，AP 自动加入 `aps`。重新关联两台无线终端后，增加国家码和无线安全策略检查，**最终 75/75 项通过**。其中 70 项首次通过，5 项 ping 第二次通过。

| 验证项 | 冷启动后实测结果 |
| --- | --- |
| RSTP | SW3 为根桥，GE0/0/1 和 GE0/0/3 为 DESI/FORWARDING。SW2 GE0/0/1 为 ALTE/DISCARDING |
| RIPv2 | SW3、R1、AR1 均使用版本 2，关闭汇总。SW3 通过 172.16.1.2 学到缺省及 192.168.30.0/24、192.168.40.0/24 |
| WLAN | 国家码 CN，开放接入，两路 `mywifi` 均为 ON。隧道转发，业务 VLAN40 |
| DHCP | AP1 取得 `192.168.40.96`，STA1 在 2.4 GHz 取得 `192.168.40.168`，手机在 5 GHz 取得 `192.168.40.192`。重启后地址可能改变，按 MAC 核对 |
| Easy-IP | AR1 的 GE0/0/0 使用 ACL2000。会话分别显示源 `192.168.30.1` 和 `192.168.40.1` 访问 `2.2.2.6` 时转换为 `1.1.1.1` |
| 终端发包 | 6 台终端分别访问 2 个模拟外网地址，PC1 访问 PC2、PC3、PC4，两台无线终端各访问 PC1，共 17 条路径。冷启动后有 6 条路径首轮丢包，复测后各路径最后一轮合计发 85 包、收 85 包 |

`verification/startup.json` 记录各设备启动文件。`verification/checks.json` 和 `verification/endpoints.json` 保留原工程的结果，`verification/cold-start/` 记录解压后复验的结果。各轮原始 ping 输出按终端名称保存，`endpoints.json` 的 `all_attempts` 包含首轮丢包和重试。`latest_sent` 和 `latest_received` 只统计每条路径最后一次完整测试。
