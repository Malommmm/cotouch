package shop.order;

public class OrderService {
    private OrderMapper orderMapper;
    @Version
    private Integer version;

    public Long createOrder(OrderCreateReqVO req) {
        OrderDO entity = new OrderDO();
        orderMapper.insert(entity);
        return 1L;
    }

    public void capturePayment(Long id) {
        if ("PENDING".equals(currentStatus(id))) {
            transitionToCaptured(id);
        }
    }

    private String currentStatus(Long id) { return "PENDING"; }
    private void transitionToCaptured(Long id) {}
}
