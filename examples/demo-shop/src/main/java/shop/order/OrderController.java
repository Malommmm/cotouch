package shop.order;

import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/api/orders")
public class OrderController {
    private OrderService orderService;

    @PostMapping
    public Long create(@RequestBody OrderCreateReqVO req) {
        return orderService.createOrder(req);
    }

    @PostMapping("/{id}/capture")
    public void capture(@PathVariable Long id) {
        orderService.capturePayment(id);
    }

    @GetMapping("/{id}")
    public OrderDO get(@PathVariable Long id) {
        return null;
    }
}
