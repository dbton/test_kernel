# Redmi air: stock configuration + KernelSU

目标设备是 Redmi `23124RN87C`，代号 `air`，MT6835，Android 13，当前固件
`V14.0.6.0.TGQCNXM`。只通过用户授权的 SSH 连接读取设备信息，没有查看本地 SSH 配置、
没有本地编译内核，没有刷写或更改启动分区。后续备份和刷写准备见下文。

## TWRP 云构建（进行中）

非官方 `air` TWRP 的 GitHub Actions 构建仍在运行，尚未确认构建或产物验收成功。
目标为 `vendor_boot`，设备树为 WIP，FBE 解密禁用，未进行刷写、切槽或真机开机验收。
公开来源、目标参数及 USB 救援要求见 [`docs/TWRP.md`](docs/TWRP.md)。

## 已完成的源码与配置检查

运行内核是 `5.15.123-android13-8-00033-g39606e3309fc-ab10974680`。
已匹配 Android 官方公共内核精确提交
[`39606e3309fcaf2b26047f43a26ad93521a1fa40`](https://android.googlesource.com/kernel/common/+/39606e3309fcaf2b26047f43a26ad93521a1fa40)。
源码来自官方 GitHub 镜像，完整源码包 SHA256 固定在 `device/air/source-lock.json`。

| 检查 | 实测结果 |
| --- | --- |
| 手机 `/proc/config.gz` | 完整导出，解压 188008 字节 |
| `.config` SHA256 | `34262dccbf163daab69f3f9408cf9f295402ffa03d2dcef64f7553bcc5e09040` |
| 手机配置符号 | 5543 项，全部找到源码定义 |
| 配置分布 | 1920 个 y，2 个 m，3516 个 n，105 个数值/字符串 |
| ARM64 可达 Kconfig | 1385 个，必需引用文件无缺失 |
| 官方 KMI 符号列表 | 32 份，全部存在、非空、记录 SHA256 |
| 源码文件总量 | 73966 个 |
| 源码版本与构建参数 | 5.15.123，android13-5.15，KMI 8，Clang r450784e |

逐项对应关系见 `device/air/source-check-symbols.json`，汇总见
`device/air/source-check.json`。这是**静态内容检查**，没有运行 Kconfig 编译器探针、
`make` 或 `olddefconfig`，不能替代配置依赖求解、真实编译/链接、完整 ABI 和手机开机测试。

小米官方 [`air-t-oss`](https://github.com/MiCode/Xiaomi_Kernel_OpenSource/tree/air-t-oss)
确实对应 Redmi 13R 5G / Redmi 13C 5G，但公开内核版本是 **5.15.94**，其 ALPS 标签
也不等同于手机当前版本。因此只用于机型映射，不用于冒充当前 5.15.123 内核的等同源码。

## 云构建策略

GitHub Actions [`air stock-config KernelSU`](https://github.com/dbton/test_kernel/actions)
由 `main` 的构建文件变更或手动触发。PR 只做静态测试，不编译内核。

1. 静态测试通过后，用手机完整配置构建原版功能基线。
2. 基线构建和产物检查全部成功后，同一运行才构建 KernelSU 版本。
3. 固定原版 Clang **14.0.7 / r450784e**，固定 pahole **1.23**。
4. 使用原版 [`tiann/KernelSU v3.3.2`](https://github.com/tiann/KernelSU/releases/tag/v3.3.2)，
   提交 `fdd2012b811825045f757d6dc502707558f140f7`，只做内建集成。
5. `olddefconfig` 前后及编译后逐项比较，任何非授权配置变化立即失败。

只允许两类配置差异：`CONFIG_KSU=y`，以及
`CONFIG_UNUSED_KSYMS_WHITELIST` 从 Google 原构建路径迁移到实际生成的非空列表。
新增 KSU 选项保持默认 n，不添加 SUSFS、调试开关或额外功能。
**不关闭 Full LTO、CFI、MODVERSIONS、TRIM_UNUSED_KSYMS、模块签名保护或 SELinux。**
工具自动生成的版本选项同样必须匹配，不能偷偷换新编译器来绕过。
首次云端归一检查发现缺少 AArch64 libc/GCC 链接环境，导致
`CC_CAN_LINK`、`CC_CAN_LINK_STATIC` 和 `UAPI_HEADER_TEST` 被自动关闭。
工作流已补充交叉用户态链接依赖，而不是允许这三项配置变化。

脚本在任何构建操作前检查 `GITHUB_ACTIONS`、官方 runner 环境和目标仓库，
本地执行 `bash scripts/build-kernel.sh stock` 会直接拒绝。
Actions 的 pahole 工具构建和内核编译均发生在 GitHub runner。

## 已完成的云构建与产物验收

[Actions #52681036981](https://github.com/dbton/test_kernel/actions/runs/52681036981)
的 static、stock、kernelsu 三个任务均成功，构建提交为
`d4ecb171551fb731753b4a222c6a06adb2b393ad`。两个版本已下载到本地
`artifacts/stock/` 与 `artifacts/kernelsu/`，完整验收记录见
[`reports/cloud-build-accepted.json`](reports/cloud-build-accepted.json)。

* 所有产物通过 `SHA256SUMS` 检查，Image 内嵌配置与交付的 `built.config` 一致。
* 手机原有 5543 项配置全部核对，功能变化仅为 `CONFIG_KSU=y`。
  KMI 白名单只有生成路径迁移，内容不变，其他 KSU 选项保持 n。
* Full LTO、CFI、MODVERSIONS、TRIM_UNUSED_KSYMS、MODULE_SIG_PROTECT、SELinux 均保留。
* 两次重编译的 `Module.symvers` 完全一致，7760 个导出符号无丢失、无 CRC 变化。
* 构建日志确认 KernelSU 内建对象及预初始化 runner 已生成。

| 下载 | 内容 | GitHub artifact 到期时间（UTC） |
| --- | --- | --- |
| [KernelSU 产物 ZIP](https://nightly.link/dbton/test_kernel/actions/runs/52681036981/air-kernelsu-52681036981.zip) | Image、压缩镜像、配置、日志、符号表与来源记录 | 2027-01-29 05:43:24 |
| [stock 基线 ZIP](https://nightly.link/dbton/test_kernel/actions/runs/52681036981/air-stock-52681036981.zip) | 同次官方配置重编译基线 | 2027-01-29 05:11:46 |

KernelSU `Image` SHA256：
`80802b60087e9adcf268f86e602a68b79ec2be7e275e49b98f088d2edfed1963`。
ZIP 为构建产物归档，**不是可刷写 ZIP**。下载服务依赖 GitHub artifact 保留期，
到期前请保存产物及校验记录。可在本地目录执行 `sha256sum -c SHA256SUMS` 验证。

## 仍需验证的内容

成功时每个版本上传 `Image`、`Image.gz`、`Image.lz4`、实际配置、配置差异报告、
`Module.symvers`、KMI 列表和来源记录、`SHA256SUMS`。KernelSU 还检查现有基线导出符号
CRC 是否改变或丢失，新增导出单独列出。失败时上传已生成的诊断材料。

**云构建和产物验收已经通过，但不代表手机开机、模块签名或 KernelSU 实际 root 功能已通过。**

* `certs/signing_key.pem` 是构建生成的私钥，不是缺失的公开源码。
  无法复现 Google 私钥或官方二进制签名，重编译不是官方二进制原样复制。
* 保留官方 release 字符串是为了 vendor module 的 vermagic 匹配，
  不意味着产物是官方签名版本。构建用户及 provenance 明确标为重编译。
* stock 的两个模块是 `zsmalloc` 与 `zram`。官方 GKI 模块签名和安装分区兼容性仍需检查，
  不应未经验证替换模块，也不能默认旧模块会信任新内核的生成签名密钥。
* MTK vendor 模块不属于公共 GKI 内核源码，本次没有重编译它们。
  两个重编译内核之间的 CRC 比较不是手机原始模块的完整 ABI 验证。
* `Image` 不是 `boot.img` 或可刷写 ZIP。最初云构建交付阶段未修改 ramdisk、AVB、
  DTBO、vendor_boot，也未使用 Magisk 修改镜像冒充官方基线。
  后续经用户授权进行了候选 boot/init_boot 文件准备，但尚未刷机。
* 手机此前 SSH 多次断线，已捕获的配置与运行证据完整留存。
  后续已提取实际 vendor 和早期启动模块并完成静态 CRC 检查，
  开机/KernelSU 实际运行验收仍未完成，详见下节。

## 刷写准备与原始备份

用户后续授权备份并开始刷机。当前已完成**备份和候选镜像准备，尚未写入分区、切槽或重启**。
详见 [`reports/flash-preflight.json`](reports/flash-preflight.json)。

* 16 个启动相关分区（boot、init_boot、vendor_boot、dtbo、vbmeta 系列两槽，
  misc、boot_para）均已保存，并在手机和电脑核对 SHA256。
* 私有原始备份和完整归档保存在电脑，手机另保留一份。
  具体存储路径不在公开文档披露，按本地私有备份记录定位。
  **原备份中的 init_boot 含当前 Magisk 修改，不冒充官方未修改镜像。**
* 从 Magisk 内嵌备份恢复了 stock ramdisk，并通过 cpio stock 状态检测及重打包后比对。
  KernelSU boot 的解包内核与已验收 Image 哈希一致。
* 检查了 190 个已安装 vendor 模块和 197 个早期启动模块，所有导入符号均找到
  内核或模块提供者，CRC 无变化、提供者无冲突。按精确源码 MODVERSIONS 规则，
  release 字符串差异只在 module_layout CRC 和其余 vermagic 标志一致时允许。
  这不替代运行时、签名、GPL/namespace 或加载顺序验收。
* 重打包工具保留的过期 AVB 哈希已在候选文件中修正。候选 `boot.img` 和
  `init_boot.img` 保存在私有备份目录，
  使用算法 NONE 的自洽描述符，**不是小米签名镜像**。原机 vbmeta 和安全配置没有更改。
* 设备已解锁、正常运行 A 槽。但本电脑没有识别到手机 USB、ADB 或 fastboot，
  SSH 是当前唯一通路。正式写入和重启前必须先建立 USB 救援通路，
  计划只试刷 B 槽，保留正常的 A 槽用于回退，不擦除用户数据。

## 隐私与证据边界

公开文档只保留复核所需的技术型号、固件版本、公共仓库 URL 和证据哈希。
个人工作目录、备份实际路径、连接别名、设备序列号、IMEI、MAC 地址和凭据不应提交。
原始采集日志、设备属性转储和分区镜像应存放在 Git 忽略的私有目录，发布前仅导出脱敏摘要。
忽略规则不会清除已跟踪文件或历史记录中的敏感信息，提交前仍需检查文档差异。
报告中的 `[private]` 表示原路径未公开，不是可直接使用的实际路径。

## 可安全在本地执行的检查

```bash
python3 -m unittest discover -s tests -v
bash -n scripts/build-kernel.sh
python3 scripts/check_source.py --source /path/to/exact/common \
  --stock device/air/stock.config --report /path/to/source-check.json
```

这些命令只检查 Python、Shell 或源码文本，不编译内核。
