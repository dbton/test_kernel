# air TWRP 云构建与验证边界

这是面向 Redmi `23124RN87C`（代号 `air`、MT6835）的**非官方、WIP TWRP**。
目标固件为 Android 13 `V14.0.6.0.TGQCNXM`。
首次构建在配置检查阶段失败，已定位恢复框架 API 与手机出厂 API 的冲突并修复。
**尚未确认镜像构建成功或产物验收通过**，实际状态以 Actions 为准。
本文不提供刷写命令，也不代表设备开机、触控或解密已验证。

## 云端构建入口

工作流为 [`air TWRP vendor_boot`](../.github/workflows/build-twrp.yml)，
实现见 [`scripts/build-twrp.sh`](../scripts/build-twrp.sh)。
只允许在 GitHub Actions 编译 `vendorbootimage`，不在本地编译，不构建或替换设备内核。
PR 仅执行静态测试，正式构建依赖静态检查通过。
可在[仓库 Actions 页面](https://github.com/dbton/test_kernel/actions/workflows/build-twrp.yml)
检查实际运行状态，本文不编造运行编号或下载链接。

工作流配置上传 `air-twrp-<run_id>` 产物，保留期为 30 天。
失败时也可能上传诊断文件，**存在 artifact 不等于镜像构建或验收成功**。
只有实际运行成功且镜像检查通过后，才可更新交付结论。

## 固定公开来源与目标参数

固定值见 [`device/air/twrp-lock.json`](../device/air/twrp-lock.json)。

| 项目 | 值 |
| --- | --- |
| 设备树 | [vbs-0/twrp_xiaomi_air](https://github.com/vbs-0/twrp_xiaomi_air) |
| 设备树提交 | `162377972ce39ec1f41eea2d84c8b9f9c5af119f` |
| manifest | [minimal-manifest-twrp/platform_manifest_twrp_aosp](https://github.com/minimal-manifest-twrp/platform_manifest_twrp_aosp)，`twrp-12.1` |
| manifest 提交 | `6dc117d9cbd08430daa16db2013560e1c4017fa8` |
| 输出镜像 | `vendor_boot.img` |
| vendor boot header / page size | 4 / 4096 字节 |
| vendor_boot 分区大小 | 67108864 字节（64 MiB） |
| super 分区大小 | 7516192768 字节 |

设备树 DTB 与原机提取 DTB 的 SHA256 匹配：
`b1b8a19120e2bac731c6338f944efa7f31bc5c3f60b8fb50fdb80e92062f5ea2`。
这仅证明 DTB 内容匹配，不证明整个设备树适配、签名可信或 recovery 可启动。
目标准备与镜像检查分别见 [`prepare_twrp.py`](../scripts/prepare_twrp.py)
和 [`check_twrp.py`](../scripts/check_twrp.py)，静态检查不能替代真机验收。

## 构建迭代记录

[首次运行 #53303573218](https://github.com/dbton/test_kernel/actions/runs/53303573218)
通过静态测试和源码同步，在 `lunch` 阶段因 SDK 32 与 `PRODUCT_SHIPPING_API_LEVEL=33`
冲突而停止，没有生成镜像。叠加配置将**独立 Android 12.1 恢复框架的构建兼容 API**
设为 32，设备真实出厂版本仍是 Android 13 / API 33，目标硬件与固件记录不变。
这不是刷入 Android 12，也不证明 Android 13 数据解密支持。

[第二次运行 #53304436234](https://github.com/dbton/test_kernel/actions/runs/53304436234)
通过静态测试和源码同步，但 Android 12.1 框架拒绝将 `mi_ext`、`system_dlkm`
声明为 super 镜像构建目标。恢复专用叠加只从该构建列表去掉这两项，
不构建或修改 super 镜像，不改变实际设备分区、fstab 或目标固件。

## 未完成的验收与安全门槛

- 设备树仍为 WIP，FBE 解密禁用，不能宣称加密 `/data` 可解密。
- 尚未通过真机开机、触控、挂载、备份恢复或 recovery 功能验收。
- 本次 TWRP 工作未刷写分区、未切换槽位、未重启设备。
- 写入或重启前必须先建立并验证 USB/ADB/fastboot 救援通路，保留正常槽位与原始备份。
  当前远程连接不能替代 USB 救援，禁止仅因云编译成功就直接试刷。
- 构建产物不是官方小米签名镜像，也不是可默认安全使用的刷机包。

## 隐私

文档仅发布必要的公开硬件事实、公共源码 URL、固定提交和证据哈希。
不披露连接别名、个人目录、设备序列号、IMEI、MAC 地址、凭据或原始设备属性转储。
原始备份和采集文件应留在 Git 忽略的私有目录，不作为公开 Actions 输入或上传产物。
