# 多工位与远程部署

集中入口登记独立边缘服务，以工位 ID 路由采集、模型、图像和证据请求。每个边缘服务保持单 worker、独立数据库及模型管理状态；集中入口不共享基线、不运行推理，也不接管远端进程。页面切换使用完整工位地址，草稿按工位隔离；关闭浏览器和离开工位页面不会停止边缘采集。

## 容器演示

在项目根目录执行：

```sh
python scripts/prepare_remote_keys.py
docker compose -f deploy/compose.yaml up --build -d
```

打开 `http://127.0.0.1:8505`，使用 `deploy/secrets/gateway.key` 内的密钥登录。默认创建两个合成边缘工位；数据分别保存在两个 Docker 卷，语言模型和摄像头不是该演示的前提。密钥文件被 Git 和镜像构建排除，不在配置或浏览器存储中保存；浏览器使用最长八小时的 HttpOnly 会话，退出登录会撤销会话，重启集中入口后需重新登录。

可通过 `SPARK_FLEET_PORT` 改集中入口端口。停止使用 `docker compose -f deploy/compose.yaml down`，保留数据卷；不要为日常停止加入 `-v`。

## 部署到多台设备

在每台边缘电脑安装项目依赖、构建前端，准备各自的访问密钥并启动：

```sh
python scripts/serve_remote.py edge --host 0.0.0.0 --port 8501 \
  --origin https://edge-a.example.com --station-id pcb-a \
  --token-file /path/to/edge-a.key --database /path/to/pcb-a/evidence.db
```

使用 TLS 反向代理托管 `--origin` 对应域名，代理只转发到该边缘服务；没有代理时可在受控内网用对应 HTTP 地址。集中入口的公网访问须使用 HTTPS，源地址应与浏览器访问地址一致，Cookie 随 HTTPS 标为 Secure；不把模型的 Ollama 端口公开到网络。

将 `config/fleet.example.json` 复制为自己的部署配置，修改 `endpoint` 为边缘地址，`token_file` 为集中入口设备可读的边缘密钥文件。相对密钥路径按配置目录解析，工位 ID 与边缘启动参数必须一致。同一地址不能登记成多个工位，登记上限为 32。

```sh
python scripts/serve_remote.py fleet --host 127.0.0.1 --port 8505 \
  --origin https://guard.example.com --token-file /path/to/gateway.key \
  --config /path/to/fleet.json
```

部署配置仅用于首次建立工位清单，之后以集中入口的 SQLite 登记库为准；页面可登记、编辑及停用工位。默认登记库与配置同目录，可用 `--fleet-db` 指定持久目录；容器使用独立 gateway-data 卷。密钥仅保存在服务端权限为 0600 的登记库，不回显或写入浏览器存储。备份登记库应按凭据保管。

新增工位、地址或密钥变更在发布前重新核验连接和身份；独立预检只代表当次检查。并发编辑按版本拒绝覆盖。停用阻止新的集中入口请求，不停止边缘采集、不删除数据；已提交请求可能仍完成。总览支持搜索、异常优先排序、状态筛选，并展示各边缘返回的模型、设备及查询时间，未知与过期不显示为正常。网关逐请求携带独立边缘密钥与工位 ID，边缘先核对身份再执行。连接失败、身份不符和状态过期保持可见；网关不重试写操作。超时后应先查看对应工位状态和证据，不能默认未执行。

## 运行与维护范围

所有登录者具有部署维护权限；当前没有个人账号或按角色授权，应在受控网络向授权运维者提供入口。工位登记和密钥更新保存后立即生效；工位标识不可修改。部署工具不通过历史 PID 接管已有服务，不替代设备上的服务管理器；跨设备升级、网络隔离和凭据分发由部署人员管理。

模型管理仍在各边缘设备执行，平台与资源读数来自所选工位。模型路径、视频路径与文件浏览也指向边缘电脑；访问者的电脑仅运行浏览器。Docker 默认演示未安装 Ollama 或视觉模型权重，须另按[模型部署](deployment.md)和[视觉接入](vision-validation.md)准备，不以集中页面在线推定模型可用。

模拟停线与实际 PLC 控制应分别展示；当前真实设备接口尚未接入，语言模型不授予生产执行权限。
