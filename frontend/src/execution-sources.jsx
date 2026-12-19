import { useState } from "react";
import {
  Alert,
  Badge,
  Button,
  Card,
  Col,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Row,
  Select,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import {
  DatabaseOutlined,
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  ThunderboltOutlined,
} from "@ant-design/icons";

const dialectNames = { postgres: "PostgreSQL", mysql: "MySQL" };
const tlsNames = {
  require: "TLS 加密",
  "verify-full": "TLS 校验证书",
  disable: "不使用 TLS",
};
const defaultPort = (dialect) => (dialect === "mysql" ? 3306 : 5432);
const when = (value) =>
  value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "—";
const connectionFields = [
  "dialect",
  "host",
  "port",
  "database",
  "user",
  "password",
  "tls",
];

function connectionPayload(values) {
  const payload = {};
  for (const key of connectionFields) {
    if (values[key] !== undefined) payload[key] = values[key];
  }
  payload.host = payload.host.trim();
  payload.database = payload.database.trim();
  payload.user = payload.user.trim();
  if (!payload.password) delete payload.password;
  return payload;
}

export function ExecutionSources({ state, request, onReload, onNotify }) {
  const [form] = Form.useForm();
  const [editing, setEditing] = useState(null);
  const [operation, setOperation] = useState(null);
  const [dialogError, setDialogError] = useState("");
  const [dialogTest, setDialogTest] = useState(null);
  const [notice, setNotice] = useState(null);
  const [testingId, setTestingId] = useState(null);
  const [deletingId, setDeletingId] = useState(null);
  const sources = state.sources || [];
  const busy = operation !== null;
  const current = editing?.source;
  const identityLocked = Boolean(current?.binding_count);
  const totalBindings = sources.reduce(
    (count, source) => count + source.binding_count,
    0,
  );
  const dialect = Form.useWatch("dialect", form) || "postgres";

  const openEditor = (source = null) => {
    setDialogError("");
    setDialogTest(null);
    setOperation(null);
    form.resetFields();
    form.setFieldsValue(
      source
        ? {
            name: source.name,
            dialect: source.dialect,
            host: source.host,
            port: source.port,
            database: source.database,
            user: source.user,
            password: "",
            tls: source.tls,
          }
        : {
            name: "",
            dialect: "postgres",
            host: "",
            port: 5432,
            database: "",
            user: "",
            password: "",
            tls: "require",
          },
    );
    setEditing({ source });
  };
  const closeEditor = () => {
    if (busy) return;
    setEditing(null);
    form.resetFields();
    setDialogError("");
    setDialogTest(null);
  };

  const onDialectChange = (value) => {
    const port = form.getFieldValue("port");
    if (!port || port === defaultPort(dialect))
      form.setFieldValue("port", defaultPort(value));
  };

  const save = async () => {
    let values;
    try {
      values = await form.validateFields();
    } catch {
      return;
    }
    const payload = {
      ...connectionPayload(values),
      name: values.name.trim(),
    };
    setOperation("save");
    setDialogError("");
    setDialogTest(null);
    try {
      if (current) {
        await request(
          `/execution-sources/${encodeURIComponent(current.source_id)}`,
          "PUT",
          payload,
        );
      } else {
        await request("/execution-sources", "POST", payload);
      }
      const message = current
        ? `执行源「${payload.name}」已更新。`
        : `执行源「${payload.name}」已创建。`;
      setEditing(null);
      form.resetFields();
      setNotice({ type: "success", message });
      onNotify(message);
      await onReload();
    } catch (error) {
      setDialogError(error.message || "执行源保存失败，请稍后重试。");
    } finally {
      setOperation(null);
    }
  };

  const testCandidate = async () => {
    let values;
    try {
      values = await form.validateFields(connectionFields);
    } catch {
      return;
    }
    if (!current && !values.password) {
      setDialogTest({ type: "error", message: "请先填写数据库密码。" });
      return;
    }
    const payload = connectionPayload(values);
    if (current) payload.source_id = current.source_id;
    setOperation("test");
    setDialogError("");
    setDialogTest(null);
    try {
      const result = await request("/execution-sources/test", "POST", payload);
      const schemas = (result.schemas || []).slice(0, 8).join("、");
      setDialogTest({
        type: "success",
        message: `连接成功。当前账号可用的 Schema：${schemas || "无"}${result.schemas?.length > 8 ? " 等" : ""}`,
      });
    } catch (error) {
      setDialogTest({
        type: "error",
        message: `连接失败：${error.message || "请检查连接参数与账号权限。"}`,
      });
    } finally {
      setOperation(null);
    }
  };

  const quickTest = async (source) => {
    setTestingId(source.source_id);
    setNotice(null);
    try {
      const result = await request(
        `/execution-sources/${encodeURIComponent(source.source_id)}/test`,
        "POST",
      );
      const message = `「${source.name}」连接成功，可用 Schema：${(result.schemas || []).slice(0, 8).join("、") || "无"}。`;
      setNotice({ type: "success", message });
      onNotify(message);
    } catch (error) {
      setNotice({
        type: "error",
        message: `「${source.name}」连接失败：${error.message || "请检查连接参数与账号权限。"}`,
      });
    } finally {
      setTestingId(null);
    }
  };

  const remove = async (source) => {
    setDeletingId(source.source_id);
    setNotice(null);
    try {
      await request(
        `/execution-sources/${encodeURIComponent(source.source_id)}`,
        "DELETE",
      );
      const message = `执行源「${source.name}」已删除。`;
      setNotice({ type: "success", message });
      onNotify(message);
      await onReload();
    } catch (error) {
      setNotice({
        type: "error",
        message: error.message || "执行源删除失败，请稍后重试。",
      });
    } finally {
      setDeletingId(null);
    }
  };

  const columns = [
    {
      title: "执行源",
      dataIndex: "name",
      key: "name",
      width: 245,
      render: (_, source) => (
        <div className="execution-source-name">
          <span className="workspace-model-icon">
            <DatabaseOutlined aria-hidden="true" />
          </span>
          <div>
            <strong>{source.name}</strong>
            <p title={source.source_id}>
              <SafetyCertificateOutlined aria-hidden="true" /> Studio 托管 ·
              凭据已加密
            </p>
          </div>
        </div>
      ),
    },
    {
      title: "数据库",
      dataIndex: "dialect",
      key: "dialect",
      width: 115,
      render: (value) => <Tag>{dialectNames[value] || value}</Tag>,
    },
    {
      title: "连接地址",
      key: "connection",
      width: 245,
      render: (_, source) => (
        <div className="execution-source-address">
          <code>
            {source.host}:{source.port}
          </code>
          <span>
            {source.database} · {source.user}
          </span>
        </div>
      ),
    },
    {
      title: "传输安全",
      dataIndex: "tls",
      key: "tls",
      width: 135,
      render: (value) => (
        <Typography.Text type={value === "disable" ? "warning" : undefined}>
          {tlsNames[value] || value}
        </Typography.Text>
      ),
    },
    {
      title: "版本绑定",
      dataIndex: "binding_count",
      key: "binding_count",
      width: 135,
      render: (count) =>
        count ? (
          <Tag color="blue">{count} 个已发布版本</Tag>
        ) : (
          <Tag>未绑定</Tag>
        ),
    },
    {
      title: "更新时间",
      dataIndex: "updated_at",
      key: "updated_at",
      width: 170,
      render: when,
    },
    {
      title: "操作",
      key: "actions",
      width: 222,
      fixed: "right",
      render: (_, source) => (
        <Space size={2} className="execution-source-actions">
          <Button
            type="link"
            size="small"
            icon={<ThunderboltOutlined aria-hidden="true" />}
            loading={testingId === source.source_id}
            disabled={
              Boolean(testingId) || Boolean(deletingId) || Boolean(editing)
            }
            onClick={() => quickTest(source)}
          >
            测试
          </Button>
          <Button
            type="link"
            size="small"
            icon={<EditOutlined aria-hidden="true" />}
            disabled={
              Boolean(testingId) || Boolean(deletingId) || Boolean(editing)
            }
            onClick={() => openEditor(source)}
          >
            编辑
          </Button>
          <Tooltip
            title={
              source.binding_count
                ? "该执行源仍被已发布版本绑定，请先在「已发布版本」解除绑定。"
                : "删除该执行源"
            }
          >
            <span>
              <Popconfirm
                title="删除执行源？"
                description={`将删除「${source.name}」，此操作不可恢复。`}
                okText="确认删除"
                cancelText="取消"
                okButtonProps={{ danger: true }}
                disabled={
                  source.binding_count > 0 ||
                  Boolean(testingId) ||
                  Boolean(deletingId) ||
                  Boolean(editing)
                }
                onConfirm={() => remove(source)}
              >
                <Button
                  type="link"
                  danger
                  size="small"
                  icon={<DeleteOutlined aria-hidden="true" />}
                  loading={deletingId === source.source_id}
                  disabled={
                    source.binding_count > 0 ||
                    Boolean(testingId) ||
                    Boolean(deletingId) ||
                    Boolean(editing)
                  }
                >
                  删除
                </Button>
              </Popconfirm>
            </span>
          </Tooltip>
        </Space>
      ),
    },
  ];

  return (
    <div className="workspace-list-page execution-sources-page">
      <div className="workspace-summary">
        <span>
          <strong>{sources.length}</strong> 个执行源
        </span>
        <span>
          <SafetyCertificateOutlined aria-hidden="true" />{" "}
          密码加密存储，不在页面与接口中回显
        </span>
        <span>
          <Badge status={totalBindings ? "processing" : "default"} />
          {totalBindings} 个已发布版本已绑定
        </span>
      </div>
      <Alert
        type="info"
        showIcon
        icon={<DatabaseOutlined aria-hidden="true" />}
        message="在 Studio 中创建并验证只读数据库连接"
        description="无需编辑配置文件或重启服务。执行源保存后即可在「已发布版本」中绑定同类型的模型；执行源与模型的数据库类型必须一致。建议使用独立的数据库只读账号。"
      />
      {notice && (
        <Alert
          id="execution-source-notice"
          type={notice.type}
          showIcon
          closable
          message={notice.message}
          onClose={() => setNotice(null)}
        />
      )}
      <Card className="workspace-table-card execution-sources-card">
        <div className="execution-sources-toolbar">
          <div>
            <strong>执行源列表</strong>
            <span>
              共 {sources.length} 条，变更立即持久化到 Studio 数据卷。
            </span>
          </div>
          <Space wrap>
            <Button
              icon={<ReloadOutlined aria-hidden="true" />}
              loading={state.busy}
              disabled={Boolean(testingId) || Boolean(deletingId)}
              onClick={() => onReload()}
            >
              刷新
            </Button>
            <Button
              type="primary"
              icon={<PlusOutlined aria-hidden="true" />}
              disabled={Boolean(testingId) || Boolean(deletingId)}
              onClick={() => openEditor()}
            >
              新增执行源
            </Button>
          </Space>
        </div>
        <Table
          rowKey="source_id"
          columns={columns}
          dataSource={sources}
          size="middle"
          pagination={false}
          scroll={{ x: 1220 }}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="还没有执行源"
              >
                <Button
                  type="primary"
                  icon={<PlusOutlined aria-hidden="true" />}
                  onClick={() => openEditor()}
                >
                  新增执行源
                </Button>
              </Empty>
            ),
          }}
        />
      </Card>
      <Modal
        open={Boolean(editing)}
        title={current ? "编辑执行源" : "新增执行源"}
        width={760}
        forceRender
        maskClosable={!busy}
        closable={!busy}
        keyboard={!busy}
        onCancel={closeEditor}
        footer={[
          <Button key="cancel" onClick={closeEditor} disabled={busy}>
            取消
          </Button>,
          <Button
            key="save"
            type="primary"
            loading={operation === "save"}
            disabled={operation === "test"}
            onClick={save}
          >
            保存
          </Button>,
        ]}
      >
        <Form
          form={form}
          layout="vertical"
          requiredMark
          autoComplete="off"
          onFinish={save}
        >
          {identityLocked && (
            <Alert
              className="execution-source-dialog-alert"
              type="warning"
              showIcon
              message={`此执行源已被 ${current.binding_count} 个已发布版本绑定`}
              description="为避免已有查询被重定向，当前仅可修改名称或密码。连接地址、数据库、账号与 TLS 等参数需先在「已发布版本」解除全部绑定。"
            />
          )}
          {dialogError && (
            <Alert
              className="execution-source-dialog-alert"
              type="error"
              showIcon
              message={dialogError}
            />
          )}
          {dialogTest && (
            <Alert
              className="execution-source-dialog-alert"
              type={dialogTest.type}
              showIcon
              message={dialogTest.message}
            />
          )}
          <Row gutter={16}>
            <Col xs={24} sm={12}>
              <Form.Item
                name="name"
                label="执行源名称"
                rules={[
                  {
                    required: true,
                    whitespace: true,
                    message: "请输入执行源名称",
                  },
                ]}
              >
                <Input
                  maxLength={80}
                  placeholder="例如：学情分析只读库"
                  autoComplete="off"
                />
              </Form.Item>
            </Col>
            <Col xs={24} sm={12}>
              <Form.Item
                name="dialect"
                label="数据库类型"
                rules={[{ required: true, message: "请选择数据库类型" }]}
              >
                <Select
                  disabled={identityLocked}
                  onChange={onDialectChange}
                  options={Object.entries(dialectNames).map(
                    ([value, label]) => ({
                      value,
                      label,
                    }),
                  )}
                />
              </Form.Item>
            </Col>
            <Col xs={24} sm={17}>
              <Form.Item
                name="host"
                label="数据库主机"
                extra="仅填写域名或 IP，不包含协议、端口或路径。Docker 访问宿主机请使用 host.docker.internal。"
                rules={[
                  {
                    required: true,
                    whitespace: true,
                    message: "请输入数据库主机",
                  },
                ]}
              >
                <Input
                  maxLength={253}
                  placeholder="host.docker.internal"
                  autoComplete="off"
                  disabled={identityLocked}
                />
              </Form.Item>
            </Col>
            <Col xs={24} sm={7}>
              <Form.Item
                name="port"
                label="端口"
                rules={[{ required: true, message: "请输入端口" }]}
              >
                <InputNumber
                  min={1}
                  max={65535}
                  precision={0}
                  disabled={identityLocked}
                  style={{ width: "100%" }}
                />
              </Form.Item>
            </Col>
            <Col xs={24} sm={12}>
              <Form.Item
                name="database"
                label="数据库名称"
                rules={[
                  {
                    required: true,
                    whitespace: true,
                    message: "请输入数据库名称",
                  },
                ]}
              >
                <Input
                  maxLength={128}
                  autoComplete="off"
                  disabled={identityLocked}
                />
              </Form.Item>
            </Col>
            <Col xs={24} sm={12}>
              <Form.Item
                name="user"
                label="数据库用户名"
                extra="建议使用仅具备只读查询权限的独立账号。"
                rules={[
                  {
                    required: true,
                    whitespace: true,
                    message: "请输入数据库用户名",
                  },
                ]}
              >
                <Input
                  maxLength={128}
                  autoComplete="off"
                  disabled={identityLocked}
                />
              </Form.Item>
            </Col>
            <Col xs={24} sm={12}>
              <Form.Item
                name="password"
                label={current ? "数据库密码（留空保持不变）" : "数据库密码"}
                extra={
                  current
                    ? "留空则继续使用已加密保存的密码；填写新密码将在保存时验证并替换。"
                    : "密码会加密保存到 Studio 数据卷，保存后不会在页面或接口中回显。"
                }
                rules={
                  current
                    ? []
                    : [{ required: true, message: "请输入数据库密码" }]
                }
              >
                <Input.Password
                  maxLength={1024}
                  placeholder={
                    current ? "不修改密码可留空" : "输入数据库只读账号密码"
                  }
                  autoComplete="new-password"
                />
              </Form.Item>
            </Col>
            <Col xs={24} sm={12}>
              <Form.Item
                name="tls"
                label="TLS 连接模式"
                extra="生产环境建议使用 TLS。本地未启用 TLS 的数据库可选择不使用 TLS。"
                rules={[{ required: true, message: "请选择 TLS 模式" }]}
              >
                <Select
                  disabled={identityLocked}
                  options={[
                    { value: "require", label: "加密连接（不校验证书）" },
                    { value: "verify-full", label: "加密并校验证书及主机名" },
                    {
                      value: "disable",
                      label: "不使用 TLS（仅本地或可信网络）",
                    },
                  ]}
                />
              </Form.Item>
            </Col>
          </Row>
          <div className="execution-source-test-row">
            <Button
              icon={<ThunderboltOutlined aria-hidden="true" />}
              loading={operation === "test"}
              disabled={operation === "save"}
              onClick={testCandidate}
            >
              测试连接
            </Button>
            <span>
              保存前会自动测试连接，测试通过后才会写入 Studio
              数据卷。当前数据库类型：{dialectNames[dialect] || dialect}。
            </span>
          </div>
        </Form>
      </Modal>
    </div>
  );
}
