# 微环光谱仪 · 测试台连接检查

在逐环测量前，先确认 Mac 经 USB 以太网卡和交换机能访问两台指定仪器。每台只发送一次 `*IDN?`，校验厂商、型号和应答完整性。程序不会复位、开光、加偏压、触发测量、改网卡配置或扫描网段。两行 PASS 仅证明通信和身份检查通过，不能说明光路、电连接或微环一致性已达标。

## 在 Mac 上运行

需要 Python 3.11+，无需安装 PyVISA 或厂商驱动。先读面板，保留已有配置。

| 仪器 | 面板路径 | 记录 | 程序发送 |
| --- | --- | --- | --- |
| Santec TSL-570 | Other → Communication → LAN | IPv4、Subnet Mask、Port Number | `*IDN?` + CR |
| Keithley 2450 | MENU → System → Communication → LAN | IPv4、Subnet Mask，Raw Socket 通常为 5025 | `*IDN?` + LF |

双击项目目录下的 **check.command**。也可以在该目录的终端运行以下命令。

```bash
python3 -m mrr
```

首次运行按提示输入激光器 IP、激光器端口、源表 IP。只检测一台可加 `--only laser` 或 `--only smu`。源表端口不同可加 `--smu-port` 指定。若需反复使用，复制 `lab.example.toml` 为 `lab.toml` 并填入实值。命令行参数优先于配置文件。程序不保存交互输入。

以下仅为独立实验网的示例，必须替换为实测值。激光器端口可配置，不能据示例推断现场端口。

```bash
python3 -m mrr --local 192.168.50.10/24 \
  --laser-ip 192.168.50.11 --laser-port 64000 --smu-ip 192.168.50.12
```

若 Wi-Fi 与有线网卡同时在线，建议用 `--local` 指定有线网卡当前的 IPv4/前缀。程序会先检查两个目标是否同属该子网，再绑定源 IP。未指定时由系统选路，成功建连后打印实际源地址。返回码 0 表示所有指定仪器均通过，1 表示至少一台失败，2 表示参数或配置有误。使用 `--json` 可得到含地址和耗时的结构化结果，序列号不输出。

## 如何排查

1. 用 `networksetup -listallhardwareports` 找 USB 网卡设备名。若为 en8，运行 `ifconfig en8` 查看 status、inet 和 netmask。交换机亮灯只能确认物理链路。仅接交换机时可能没有 DHCP。
2. 独立交换机上的三台主机需要使用互不重复、互相可达的地址。若 Mac 是 169.254.x.x/16 而仪器是 192.168.x.x/24，先核对两台仪器的地址和掩码，再为 USB 网卡选择同网段空闲地址。避免与 Wi-Fi 网段重叠。不要更改 Wi-Fi、默认路由或已有实验室网络设置。
3. TCP 超时可用 `route -n get 192.168.50.11`（替换为面板地址）确认 interface 指向有线网卡。连接被拒绝则核对 LAN 服务和端口。系统拒绝访问时检查终端的本地网络权限。
4. IDN 超时表示已建立 TCP。检查其他控制软件是否占用仪器，确认源表使用 Raw Socket 且命令集支持身份查询。若显示其他型号，先核实设备地址及兼容模式，再继续实验。

## 开发与实验记录

- `mrr/instruments.py` 负责 TCP 通信、应答分包和型号校验。`mrr/cli.py` 负责输入、配置及结果输出。
- `python3 -m unittest discover -s tests -v` 运行离线测试。GitHub Actions 对 push 和 pull request 运行同一组测试，无需连接实验室网络。
- `lab.toml`、`reports/` 和 `data/` 已排除在版本控制之外。正式测量前，可在填好配置后运行 `mkdir -p reports && python3 -m mrr --json > "reports/check-$(date +%Y%m%d-%H%M%S).json"`。
- 后续逐环一致性分析建议记录芯片编号、环号与接头映射、温度、偏振、片上入射功率、偏置和扫谱方向。相同条件下比较谐振波长偏差、FSR、FWHM 和扣暗电流后的峰值。先复测同一环以估计测量重复性。此版本不采集光谱。

## 仪器手册

- [Santec TSL-570 Operation Manual，§7.3 和 §7.4.3](https://www.santec.com/dcms_media/other/instruments_TSL-570-M-E.pdf#page=57)
- [Keithley 2450 Reference Manual，LAN interface protocols](https://download.tek.com/manual/2450-901-01E_Sept_2019_Ref.pdf#page=50)

## 可选 · 用 Mac 给仪器分配地址

仅适用于 Mac、激光器和源表组成的独立交换机网络，USB 网卡初始设置应为使用 DHCP、自分配地址。不要接入办公网、路由器或其他上联。启动器使用 macOS 内置的 `bootpd` 和单独的临时配置，不修改系统的 `/etc/bootpd.plist`，不提供默认网关、DNS 或互联网共享。系统可以保留租约记录。

1. 填好 `lab.toml`。必须包含 `local`（服务器私有 IPv4/24）、两个仪器地址、端口和超时。例如服务器用 192.168.50.10/24，激光器固定在 192.168.50.100，源表预留 192.168.50.101。
2. 在项目目录新建 `lab-dhcp.toml`。下面全是示例值。将网卡名、网卡和仪器 MAC 替换为现场值。两份本机配置均由 Git 忽略。

```toml
interface = "en8"
adapter_mac = "02:00:00:00:00:01"
smu_mac = "02:00:00:00:00:02"
laser_mac = "02:00:00:00:00:03"
laser_auto = false
```

3. 在项目目录运行 `./start-dhcp.command --check` 检查网卡和配置，不启动服务。双击 `start-dhcp.command`，按提示确认隔离接线并在终端输入本机管理员密码。只有临时 IP 配置和系统 DHCP 服务使用管理员权限。
4. 在 2450 上选 Auto 并按 Apply Settings。默认仅允许源表的 MAC，地址池只有 `smu_ip`。激光器保留静态地址。若两台都已切换到自动获取，先将 `laser_auto` 设为 true，预留 `smu_ip` 和紧随其后的空闲地址。两台仪器按租约中的 MAC 识别，实际地址可能与原配置不同。后续单独运行连接检查时请按面板值覆盖地址。
5. 窗口会自动重试身份查询，已通过的设备不再查询。最多 40 轮，此后服务继续运行。保持窗口打开，实验结束按 Ctrl+C 停止服务并恢复 DHCP 客户端。若意外中断，检查 USB 网卡是否已恢复「使用 DHCP」，必要时重新插拔转接器。不要在实验中途切换网络配置。

若未收到租约，核对源表背面 LAN 口与网线、网卡名和 MAC、系统是否已有 DHCP 服务。不要关闭防火墙或执行 LXI LAN Reset 来代替排查。
