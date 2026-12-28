# 商品识别交接

- 基于 `d1168db`，分支 `refactor/vine-goods-readonly`。原先牌桌识别会导入购买模块，商品读取也会反向加载它。
- 牌局与交易共用 `vine_shop_goods.shop_page`。读商品额外核对账本和遮挡，交易仍由 `vine_shop` 核验与执行。原商品类型和页面读取入口继续可用。
- `tests.test_vine_shop_goods.ShopBoundaryTests` 检查独立加载、旧入口与额外页面条件。已核对亮暗房间、商品、库存、刷新、局内恢复、出售和异常停手的离线回归。
- 未运行真实牌局，也未实际买卖。恢复模块读取线索余额仍沿用 `vine_shop._clues`，本次只解除商品读取与交易的循环。
