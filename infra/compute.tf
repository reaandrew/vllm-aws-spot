data "aws_ssm_parameter" "ecs_gpu_ami" {
  count = var.ami_id == null ? 1 : 0
  name  = "/aws/service/ecs/optimized-ami/amazon-linux-2023/gpu/recommended/image_id"
}

resource "aws_launch_template" "worker" {
  name                   = "${var.name}-worker"
  image_id               = local.ami_id
  update_default_version = true

  user_data = base64encode(templatefile("${path.module}/templates/worker.sh.tftpl", {
    cluster_name = local.cluster_name
    region       = var.region
    table_name   = local.controller_name
    model_name   = var.served_model_name
    share_gpu    = var.guard_model != null
    activity_gz  = base64gzip(file("${path.module}/../automation/activity.py"))
  }))

  iam_instance_profile {
    arn = aws_iam_instance_profile.worker.arn
  }

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  network_interfaces {
    device_index                = 0
    associate_public_ip_address = true
    delete_on_termination       = true
    security_groups             = [aws_security_group.worker.id]
  }

  block_device_mappings {
    device_name = "/dev/xvda"
    ebs {
      volume_type           = "gp3"
      volume_size           = var.root_volume_gib
      encrypted             = true
      delete_on_termination = true
    }
  }

  dynamic "tag_specifications" {
    for_each = ["instance", "volume", "network-interface"]
    content {
      resource_type = tag_specifications.value
      tags          = merge(local.tags, { Name = "${var.name}-worker" })
    }
  }
}

resource "aws_autoscaling_group" "worker" {
  name                      = local.asg_name
  min_size                  = 0
  desired_capacity          = 0
  max_size                  = max(1, var.workers)
  vpc_zone_identifier       = aws_subnet.public[*].id
  capacity_rebalance        = true
  health_check_type         = "EC2"
  wait_for_capacity_timeout = "15m"
  target_group_arns         = aws_lb_target_group.api[*].arn

  mixed_instances_policy {
    instances_distribution {
      on_demand_base_capacity                  = 0
      on_demand_percentage_above_base_capacity = 0
      spot_allocation_strategy                 = "price-capacity-optimized"
      spot_max_price                           = var.spot_max_price
    }
    launch_template {
      launch_template_specification {
        launch_template_id = aws_launch_template.worker.id
        version            = aws_launch_template.worker.latest_version
      }
      dynamic "override" {
        for_each = var.instance_types
        content {
          instance_type = override.value
        }
      }
    }
  }

  # Provider default tags skip this resource. Workers get theirs from the launch template.
  dynamic "tag" {
    for_each = local.tags
    content {
      key                 = tag.key
      value               = tag.value
      propagate_at_launch = false
    }
  }

  instance_refresh {
    strategy = "Rolling"
    preferences {
      min_healthy_percentage = 0
    }
  }

  lifecycle {
    # The controller is the only owner of live capacity.
    ignore_changes = [desired_capacity]
  }

  depends_on = [
    aws_route.internet,
    aws_route_table_association.public,
    aws_vpc_security_group_egress_rule.worker_https,
    aws_iam_role_policy_attachment.worker,
    aws_iam_role_policy.worker_heartbeat,
  ]
}
