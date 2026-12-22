"""Small, opt-in embedding smoke test. Only synthetic texts are sent."""
import argparse
import time
from pathlib import Path
from codex_relay import embedding, embedding_client as sf, project

# Each query has one intended match in the document list.
CASES = [
    ("支付回调可能重复到达，以交易流水号做幂等。", "收到两次银行通知怎么防止多扣钱？"),
    ("访客不得查看其他人的订单详情。", "没有登录能看别人的购买清单吗？"),
    ("附件最大十兆，超出直接拒绝上传。", "多大的文件会被拦住？"),
    ("当月账单从下月一日开始下载。", "本月的消费明细最早何时拿到？"),
    ("恢复误删文章要到回收站，保留七天。", "手滑移除的帖子还能找回来多久？"),
    ("服务端成功落库后再向队列发通知。", "数据库没提交之前能发消息吗？"),
    ("导出文件用带 BOM 的 UTF-8，解决表格软件中文乱码。", "Excel 打开报表全是奇怪符号怎么解决？"),
    ("退款审核超过两天自动转人工处理。", "退货款迟迟没人审批会怎样？"),
]
DISTRACTORS = [
    "每笔付款都发送一封交易确认邮件。", "游客可直接浏览商品列表。",
    "文章标题最多八十个字。", "选择文件后立即显示图片缩略图。",
    "每天零点同步订单状态。", "历史账单的下载链接一小时后过期。",
    "导出过的表格可以多次重复下载。", "修改昵称要重新登录。",
]


# Similar alternatives are intentionally included. Labels test retrieval, not authorization.
PROJECT = [
    ("修正上次讨论：游客结算最终只收邮箱，手机不再必填。", "未注册买家最后到底需要填哪种联系方式？",
     "最初的游客结算表设计需要同时填写邮箱和手机。"),
    ("删除账户后，发票因审计要求仍需留档。", "注销用户时为什么没有把票据一起清掉？",
     "删除发票要填写原因，注销账户时要二次确认。"),
    ("先放弃双写，两个库如果一个成功一个失败，很难确定该信谁。", "当初为何没把每笔变更同时保存两份？",
     "双写方案的性能测试显示延迟增加了五毫秒。"),
    ("已确认登录超时只对后台管理人员生效，普通买家沿用旧值。", "最终缩短会话时长的是哪类账号？",
     "建议所有账号登录超时都缩短为十五分钟，等产品答复。"),
    ("导出拆成后台任务后，大文件生成期间网关不再断开。", "下载巨型报表时的 504 是怎么解决的？",
     "网关返回 504 的问题只在导出超过十万行的报表时出现。"),
    ("OrderStore.Save 接收外部传来的事务，失败由上层统一回滚。", "哪一处持久化代码把撤销写入的责任交给了调用者？",
     "OrderStore.Delete 自己开启事务，调用失败时内部执行回滚。"),
    ("对账进程允许重复跑，唯一索引会拦下相同批次的第二次入账。", "半夜的财务作业重试，如何避免账面金额翻倍？",
     "对账进程每晚两点执行，失败时最多重试两次。"),
    ("最终决定用标准库实现，离线安装的机器无法访问依赖仓库。", "为什么最后不引入第三方包？",
     "有人建议用第三方包替代标准库，维护成本会更低。"),
    ("灰度阶段只有北区拿到新版计价逻辑，其他地区需要等下一轮。", "第一批会按新算法算钱的用户在哪里？",
     "下一轮计价逻辑将推向南区，北区用户沿用上轮配置。"),
    ("测试时我们只用假短信网关验证了验证码发送流程。", "验证码功能的验收里哪段外部依赖是模拟的？",
     "短信网关的线上可用性检查已经完成，验证码模板已备案。"),
    ("索引只收录公开文章，草稿留在作者本机，避免搜索结果泄密。", "为什么搜不到尚未发表的内容？",
     "搜索结果按发表时间排序，前十篇公开文章会置顶。"),
    ("网络中断时先记到本地队列，恢复联网后自动补传。", "没信号时录入的巡检表怎样送回服务器？",
     "巡检表必须从服务器下载，第一次使用需要联网。"),
    ("改口了，生产环境不要自动部署，只构建镜像交付。", "最新要求允许流水线把版本直接发布到线上吗？",
     "草案中流水线在镜像构建后自动部署生产环境。"),
    ("页面只负责预览，服务端重新计算折扣作为结算依据。", "前后端优惠金额不一致时，以哪边为准？",
     "前端页面曾经出现折扣计算结果与服务端不同的问题。"),
    ("在写入之前检查整个文件，任意一行不合格都拒绝整批。", "表格里仅一条数据出错，其他记录还会被导入吗？",
     "旧版表格导入跳过有错的行，其他数据照常写入。"),
    ("有意把数据库迁移放在开关切换前，这样旧版本仍能读新增字段。", "先调整表结构后启用功能，兼容性方面的考虑是什么？",
     "切换开关后需要检查数据库新增字段是否正确展示。"),
]


def batches(items, model, query=False):
    size = sf.endpoint(model).batch_size
    return [v for i in range(0, len(items), size)
            for v in sf.encode(items[i:i+size], model, query=query)]


def evaluate(model, project=False):
    if project:
        docs, questions, distractors = zip(*PROJECT)
    else:
        docs, questions = zip(*CASES)
        distractors = DISTRACTORS
    start = time.monotonic()
    vectors = batches(list(docs)+list(distractors), model)
    queries = batches(questions, model, query=True)
    ranks = []
    for expected, query in enumerate(queries):
        scores = [sum(a*b for a, b in zip(query, v)) for v in vectors]
        ranks.append(sorted(range(len(scores)), key=scores.__getitem__, reverse=True).index(expected)+1)
    print(sf.endpoint(model).model, "top1", ranks.count(1), "top3", sum(r <= 3 for r in ranks),
          "queries", len(ranks), "MRR", round(sum(1/r for r in ranks)/len(ranks), 3),
          "seconds", round(time.monotonic()-start, 2), "misses",
          [i+1 for i, rank in enumerate(ranks) if rank != 1], flush=True)
    return ranks


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send", required=True, action="store_true",
                        help="Send synthetic data to the configured endpoint. May incur charges.")
    parser.add_argument("--project", type=Path)
    parser.add_argument("--model", nargs="+")
    parser.add_argument("--project-cases", action="store_true",
                        help="Use 16 synthetic project questions with similar alternatives")
    args = parser.parse_args()
    root = args.project or project.locate(Path.cwd())
    for model in args.model or [None]:
        try:
            evaluate(embedding.resolve(root, model), args.project_cases)
        except (sf.EmbeddingError, ValueError, OSError) as error:
            parser.exit(1, f"{error}\n")
