# 交接

基线 825a81c，协议草案见 docs/workshop-types.md。桌面端在 workshop_cloud.Client 分发，workshop_page 展示，保留 preview.py 原入口。
使用 ok-script 3.0.26、临时目录、离屏 Qt 和本机 HTTP 服务验证。旧版 825a81c 和新端对接两种模拟服务均通过。未接入真实服务、未发布或修改安装版。
已在 #378 说明分工。待独立服务维护者确认能力头、kind/schema 及大小限制，按文档完成新旧端真实联调后再启用业务数据类型。
