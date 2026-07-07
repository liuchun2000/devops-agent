# third-depend 说明

该目录用于存放外部依赖与连接信息。

当前 V1 约定：

- SSH 或跳板机连接信息使用 JSON 文件保存。
- CLI 可通过 `--connection-file` 指向该目录下的文件名。

示例：

```json
{
  "mode": "ssh",
  "host": "10.0.0.2",
  "user": "root",
  "port": 22,
  "password": "rootpass",
  "jump_host": {
    "host": "10.0.0.1",
    "user": "jump",
    "port": 2222,
    "password": "jumppass"
  }
}
```

补充说明：

- 当前 V1 默认通过密码完成 SSH 登录
- 连接时遇到主机指纹确认提示会自动接受
- 如果通过 jumpserver 连接，需同时提供跳板机密码和目标机密码
- 远端执行 `sudo` 命令时，会使用目标机密码自动完成提权
