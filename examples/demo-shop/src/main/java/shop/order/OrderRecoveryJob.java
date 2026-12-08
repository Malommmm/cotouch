package shop.order;

public class OrderRecoveryJob {
    private OrderMapper orderMapper;

    @Scheduled(cron = "0 */5 * * * *")
    public void reconcileStuckCaptures() {
        OrderDO repaired = new OrderDO();
        orderMapper.updateById(repaired);
    }
}
