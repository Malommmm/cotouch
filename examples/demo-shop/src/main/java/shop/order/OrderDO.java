package shop.order;

import com.baomidou.mybatisplus.annotation.TableField;
import com.baomidou.mybatisplus.annotation.TableName;

@TableName("orders")
public class OrderDO {
    private Long id;
    @TableField("customer_ref")
    private String customerRef;
    @TableField("total_cents")
    private Long totalCents;
    private String status;
    private Integer version;
}
