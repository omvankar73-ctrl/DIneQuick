# Order lifecycle

The workflow uses the existing `Order.Status` values. The model's `Ready for Pickup` state is presented to customers as **Ready** in the progress tracker.

Manager transitions:

- Pending → Confirmed or Rejected
- Confirmed → Preparing
- Preparing → Ready for Pickup
- Ready for Pickup → Out for Delivery
- Out for Delivery → Delivered

Managers must provide a reason when rejecting a pending order. Customers may cancel their own Pending or Confirmed orders; a cancellation reason is optional. Delivered, Cancelled, and Rejected orders are final and cannot be reopened through the normal status update views.

Every new order starts a status history entry at Pending. Subsequent status changes record the previous and new status, timestamp, actor, and any reason. Existing orders keep their current status and begin accumulating history when Phase 6 transitions are used.
