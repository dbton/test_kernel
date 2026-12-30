# Redmi air: stock configuration + KernelSU

目标设备是 Redmi `23124RN87C`，代号 `air`，MT6835，Android 13，当前固件
`V14.0.6.0.TGQCNXM`。只通过 `ssh hm` 读取设备信息，没有查看本地 SSH config、
没有本地编译内核、没有刷写或更改手机。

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

## 产物及仍需验证的内容

成功时每个版本上传 `Image`、`Image.gz`、`Image.lz4`、实际配置、配置差异报告、
`Module.symvers`、KMI 列表和来源记录、`SHA256SUMS`。KernelSU 还检查现有基线导出符号
CRC 是否改变或丢失，新增导出单独列出。失败时上传已生成的诊断材料。

**目前不能将仓库中存在工作流等同于构建成功。以 Actions 实际成功运行和完整产物为准。**

* `certs/signing_key.pem` 是构建生成的私钥，不是缺失的公开源码。
  无法复现 Google 私钥或官方二进制签名，重编译不是官方二进制原样复制。
* 保留官方 release 字符串是为了 vendor module 的 vermagic 匹配，
  不意味着产物是官方签名版本。构建用户及 provenance 明确标为重编译。
* stock 的两个模块是 `zsmalloc` 与 `zram`。官方 GKI 模块签名和安装分区兼容性仍需检查，
  不应未经验证替换模块，也不能默认旧模块会信任新内核的生成签名密钥。
* MTK vendor 模块不属于公共 GKI 内核源码，本次没有重编译它们。
  两个重编译内核之间的 CRC 比较不是手机原始模块的完整 ABI 验证。
* `Image` 不是 `boot.img` 或可刷写 ZIP。本次不修改 ramdisk、AVB、DTBO、vendor_boot，
  不生成或使用包含当前 Magisk 修改的 boot 作为官方基线，不刷机。
* 手机后续 SSH 多次断线，已捕获的配置与运行证据完整留存，
  vendor 模块全量提取和开机/KernelSU 实际运行验收尚未完成。

## 可安全在本地执行的检查

```bash
python3 -m unittest discover -s tests -v
bash -n scripts/build-kernel.sh
python3 scripts/check_source.py --source /path/to/exact/common \
  --stock device/air/stock.config --report /path/to/source-check.json
```

这些命令只检查 Python、Shell 或源码文本，不编译内核。
