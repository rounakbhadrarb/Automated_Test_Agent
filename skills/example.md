# Test Skill: example

> Template for a module skill file. Copy it to `skills/<module>.md` (the module name
> must match a key in `agent_config.json` → `modules`) and replace every section with
> details from your own test suite. The generator passes this file to the LLM as
> context, so concrete, accurate examples matter more than prose.

## Package & Paths
- Feature file: `src/test/resources/features/orders/Orders.feature`
- StepDef class: `com.example.tests.orders.stepdefinitions.OrdersStepDef`
- StepDef file: `src/test/java/com/example/tests/orders/stepdefinitions/OrdersStepDef.java`

## Required Imports
```java
import com.example.tests.orders.util.OrdersApiHelper;
import io.cucumber.java.en.Given;
import io.cucumber.java.en.When;
import io.cucumber.java.en.Then;
import org.junit.Assert;
```

## Class Declaration
```java
public class OrdersStepDef {
    private final OrdersApiHelper helper = new OrdersApiHelper();
    private Order order;
    // step methods ...
}
```

## Available Utility Classes
| Class | Purpose |
|-------|---------|
| `OrdersApiHelper` | Create, fetch and cancel orders through the REST API |

## Existing Step Catalog
List the most-used existing steps so the LLM reuses their wording:
- `an order "(.+?)" with (\d+) items$`
- `the order is cancelled`
- `the order status is "(.+?)"$`

## Worked Examples

### Example 1: Cancel an unshipped order
```gherkin
  @US-12345
  Scenario: Cancel an order before shipping
    Given an order "ORD-1" with 2 items
    When the order is cancelled
    Then the order status is "Cancelled"
```

```java
    @When("the order is cancelled")
    public void the_order_is_cancelled() {
        helper.cancel(order);
    }
```

## Generation Rules
- Reuse an existing step whenever its wording matches the behaviour.
- One scenario per acceptance criterion, plus one or two edge cases.
- Assert through the helper class; never call internal services directly.
