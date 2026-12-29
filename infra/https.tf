# Everything here is off unless var.https is set.
resource "aws_security_group" "alb" {
  count       = var.https == null ? 0 : 1
  name        = "${var.name}-alb"
  description = "Shared HTTPS endpoint"
  vpc_id      = aws_vpc.main.id
}

resource "aws_vpc_security_group_ingress_rule" "alb_client" {
  count             = var.https == null ? 0 : 1
  security_group_id = aws_security_group.alb[0].id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "${var.https.client_ipv4}/32"
}

resource "aws_vpc_security_group_egress_rule" "alb_worker" {
  count                        = var.https == null ? 0 : 1
  security_group_id            = aws_security_group.alb[0].id
  ip_protocol                  = "tcp"
  from_port                    = 8000
  to_port                      = 8000
  referenced_security_group_id = aws_security_group.worker.id
}

resource "aws_vpc_security_group_ingress_rule" "worker_alb" {
  count                        = var.https == null ? 0 : 1
  security_group_id            = aws_security_group.worker.id
  ip_protocol                  = "tcp"
  from_port                    = 8000
  to_port                      = 8000
  referenced_security_group_id = aws_security_group.alb[0].id
}

resource "aws_lb" "api" {
  count                      = var.https == null ? 0 : 1
  name                       = "${var.name}-alb"
  load_balancer_type         = "application"
  internal                   = false
  ip_address_type            = "ipv4"
  subnets                    = aws_subnet.public[*].id
  security_groups            = [aws_security_group.alb[0].id]
  idle_timeout               = 180
  drop_invalid_header_fields = true
  depends_on                 = [aws_route.internet]
}

resource "aws_lb_target_group" "api" {
  count                = var.https == null ? 0 : 1
  name                 = "${var.name}-tg"
  target_type          = "instance"
  protocol             = "HTTP"
  port                 = 8000
  vpc_id               = aws_vpc.main.id
  deregistration_delay = 60

  health_check {
    path                = "/health"
    matcher             = "200"
    interval            = 15
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 2
  }
}

resource "aws_lb_listener" "https" {
  count             = var.https == null ? 0 : 1
  load_balancer_arn = aws_lb.api[0].arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = var.https.certificate_arn

  default_action {
    type = "fixed-response"
    fixed_response {
      content_type = "text/plain"
      message_body = "Not found"
      status_code  = "404"
    }
  }
}

resource "aws_lb_listener_rule" "api" {
  for_each = var.https == null ? {} : {
    models = { priority = 10, method = "GET", path = "/v1/models" }
    chat   = { priority = 20, method = "POST", path = "/v1/chat/completions" }
  }
  listener_arn = aws_lb_listener.https[0].arn
  priority     = each.value.priority

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.api[0].arn
  }
  condition {
    http_request_method {
      values = [each.value.method]
    }
  }
  condition {
    path_pattern {
      values = [each.value.path]
    }
  }
}
